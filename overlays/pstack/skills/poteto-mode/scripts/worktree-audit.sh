#!/usr/bin/env bash
# Read-only worktree prune audit for Antigravity. Classifies every git worktree
# by size, merge state, uncommitted work, remote/PR state, and the most recent
# Antigravity conversation in this workspace that operated in it. Emits a table
# sorted by size with a suggested bucket. Never deletes anything; deletion stays
# a human-gated step in the playbook.
#
# Usage: worktree-audit.sh [-b|--base <ref>] [repo-path]
#   repo-path defaults to the current repo.
#   -b sets the ref the MERGED column checks against (e.g. origin/integration).
#   Without it the base is origin/HEAD, then origin/main, then origin/master.
#   origin/HEAD is the remote's default branch, not necessarily the branch PRs
#   merge into; pass -b when they differ.
set -u

base=""
while [ $# -gt 0 ]; do
	case "$1" in
	-b|--base) [ $# -ge 2 ] || { echo "error: $1 needs a ref" >&2; exit 2; }; base="$2"; shift 2 ;;
	-h|--help) sed -n '2,/^set -u/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
	-*) echo "error: unknown option: $1" >&2; exit 2 ;;
	*) break ;;
	esac
done

repo="${1:-$(git rev-parse --show-toplevel 2>/dev/null)}"
[ -z "$repo" ] && { echo "not in a git repo; pass a repo path" >&2; exit 1; }
cd "$repo" || exit 1
git rev-parse --git-dir >/dev/null 2>&1 || { echo "error: not a git repo: $repo" >&2; exit 1; }

# Main worktree is the first entry; everything else is a candidate.
main_wt=$(git worktree list --porcelain | awk '/^worktree /{print $2; exit}')

if [ -z "$base" ]; then
	for cand in "$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null)" origin/main origin/master; do
		[ -n "$cand" ] && git rev-parse --verify --quiet "$cand^{commit}" >/dev/null && { base="$cand"; break; }
	done
	[ -z "$base" ] && { echo "error: no base ref (origin/HEAD, origin/main, origin/master all missing); pass -b <ref>" >&2; exit 1; }
	echo "warn: no -b given; MERGED checks against $base" >&2
fi

case "$base" in
origin/*) git fetch origin "+refs/heads/${base#origin/}:refs/remotes/$base" --quiet 2>/dev/null \
	|| echo "warn: could not fetch $base; merged column may be stale" >&2 ;;
esac
git rev-parse --verify --quiet "$base^{commit}" >/dev/null 2>&1 || { echo "error: base ref not found: $base" >&2; exit 1; }

if stat -c %Y / >/dev/null 2>&1; then
	stat_fmt=(-c '%Y %n'); fmt_day() { date -d "@$1" '+%Y-%m-%d'; }
else
	stat_fmt=(-f '%m %N'); fmt_day() { date -r "$1" '+%Y-%m-%d'; }
fi

prs=$(mktemp)
conv_transcripts=$(mktemp)
cleanup() { rm -f "$prs" "$conv_transcripts"; }
trap cleanup EXIT

if command -v origin >/dev/null 2>&1 \
	&& raw=$(origin pr list --author "@me" --state all --limit 1000 \
		--json number,status,headRef 2>/dev/null); then
	printf '%s' "$raw" | jq '[.[] | {number, state: .status, head: .headRef}]' > "$prs" 2>/dev/null
elif command -v gh >/dev/null 2>&1 \
	&& raw=$(gh pr list --author "@me" --state all --limit 1000 \
		--json number,state,headRefName 2>/dev/null); then
	printf '%s' "$raw" | jq '[.[] | {number, state: (.state | ascii_downcase), head: .headRefName}]' > "$prs" 2>/dev/null
fi
[ -s "$prs" ] || echo "[]" > "$prs"

# Resolve workspace-scoped Antigravity transcripts via ConversationService
# (including child conversations started by subagents/swarms). Never glob
# ~/.gemini/antigravity/brain/*/ directly (crosses project boundaries).
# When Language Server env vars are absent, an RPC fails, or pagination is
# truncated, stay conservative (LAST_CHAT=unknown and BUCKET=verify-recent-chat).
chat_lookup_ok=no
app_data_dir="${ANTIGRAVITY_APP_DATA_DIR:-$HOME/.gemini/antigravity}"
list_convs_page() {
	local payload="$1"
	curl -fsS -X POST \
		"http://${ANTIGRAVITY_LS_ADDRESS}/product.v1.ConversationService/ListConversations" \
		-H "Content-Type: application/json" \
		-H "Connect-Protocol-Version: 1" \
		-H "x-antigravity-csrf-token: ${ANTIGRAVITY_CSRF_TOKEN}" \
		-d "$payload" 2>/dev/null
}

if [ -n "${ANTIGRAVITY_LS_ADDRESS:-}" ] \
	&& [ -n "${ANTIGRAVITY_CSRF_TOKEN:-}" ] \
	&& [ -n "${ANTIGRAVITY_PROJECT_ID:-}" ] \
	&& command -v curl >/dev/null 2>&1 \
	&& command -v jq >/dev/null 2>&1; then
	top_ids=$(mktemp)
	all_ids=$(mktemp)
	page_token=""
	page_count=0
	max_pages=10
	lookup_err=0
	while [ "$page_count" -lt "$max_pages" ]; do
		if [ -n "$page_token" ]; then
			payload=$(jq -nc --arg pid "$ANTIGRAVITY_PROJECT_ID" --arg pt "$page_token" \
				'{projectId: $pid, pageSize: 100, includeArchived: true, pageToken: $pt}')
		else
			payload=$(jq -nc --arg pid "$ANTIGRAVITY_PROJECT_ID" \
				'{projectId: $pid, pageSize: 100, includeArchived: true}')
		fi
		if ! resp=$(list_convs_page "$payload") || ! printf '%s' "$resp" | jq -e 'has("conversations")' >/dev/null 2>&1; then
			lookup_err=1
			break
		fi
		printf '%s' "$resp" | jq -r '.conversations[]?.id // empty' >> "$top_ids"
		page_token=$(printf '%s' "$resp" | jq -r '.nextPageToken // empty')
		page_count=$((page_count + 1))
		[ -z "$page_token" ] && break
	done
	# If pagination was truncated at max_pages, stay conservative rather than missing recent chats.
	[ -n "$page_token" ] && lookup_err=1

	if [ "$lookup_err" -eq 0 ]; then
		cp "$top_ids" "$all_ids"
		# Query child conversations (swarm workers / subagents) for each top-level conversation.
		while IFS= read -r parent_cid; do
			[ -z "$parent_cid" ] && continue
			child_token=""
			child_pages=0
			while [ "$child_pages" -lt 5 ]; do
				if [ -n "$child_token" ]; then
					cpayload=$(jq -nc --arg pid "$ANTIGRAVITY_PROJECT_ID" --arg pcid "$parent_cid" --arg pt "$child_token" \
						'{projectId: $pid, parentConversationId: $pcid, pageSize: 100, includeArchived: true, pageToken: $pt}')
				else
					cpayload=$(jq -nc --arg pid "$ANTIGRAVITY_PROJECT_ID" --arg pcid "$parent_cid" \
						'{projectId: $pid, parentConversationId: $pcid, pageSize: 100, includeArchived: true}')
				fi
				if ! cresp=$(list_convs_page "$cpayload") || ! printf '%s' "$cresp" | jq -e 'type == "object"' >/dev/null 2>&1; then
					lookup_err=1
					break 2
				fi
				printf '%s' "$cresp" | jq -r '.conversations[]?.id // empty' >> "$all_ids"
				child_token=$(printf '%s' "$cresp" | jq -r '.nextPageToken // empty')
				child_pages=$((child_pages + 1))
				[ -z "$child_token" ] && break
			done
			if [ -n "$child_token" ]; then
				lookup_err=1
				break
			fi
		done < "$top_ids"
	fi

	if [ "$lookup_err" -eq 0 ]; then
		chat_lookup_ok=yes
		sort -u "$all_ids" | while IFS= read -r cid; do
			[ -z "$cid" ] && continue
			tpath="$app_data_dir/brain/$cid/.system_generated/logs/transcript.jsonl"
			[ -f "$tpath" ] && printf '%s\n' "$tpath"
		done > "$conv_transcripts"
	fi
	rm -f "$top_ids" "$all_ids"
fi

now=$(date +%s)

echo "# base: $base"
printf "SIZE\tAGE\tMERGED\tDIRTY\tREMOTE\tPR\tLAST_CHAT\tBUCKET\tWORKTREE\n"

git worktree list --porcelain | awk '/^worktree /{print $2}' | while read -r wt; do
	[ "$wt" = "$main_wt" ] && continue

	size=$(du -sh "$wt" 2>/dev/null | awk '{print $1}')
	head=$(git -C "$wt" rev-parse HEAD 2>/dev/null)
	head_ts=$(git -C "$wt" log -1 --format='%ct' HEAD 2>/dev/null || echo 0)
	age=$([ "$head_ts" -gt 0 ] 2>/dev/null && echo "$(( (now - head_ts) / 86400 ))d" || echo "?")

	git merge-base --is-ancestor "$head" "$base" 2>/dev/null && merged=YES || merged=no

	porcelain=$(git -C "$wt" status --porcelain 2>/dev/null)
	if [ -z "$porcelain" ]; then dirty=clean
	elif printf '%s\n' "$porcelain" | grep -qv '^??'; then
		dirty="wip:$(printf '%s\n' "$porcelain" | grep -cv '^??')"
	else dirty="scratch:$(printf '%s\n' "$porcelain" | grep -c '^??')"; fi

	branch=$(git -C "$wt" symbolic-ref --quiet --short HEAD 2>/dev/null || echo "")
	if [ -z "$branch" ]; then remote=detached
	elif git -C "$wt" show-ref --verify --quiet "refs/remotes/origin/$branch"; then
		[ "$(git -C "$wt" rev-parse "origin/$branch" 2>/dev/null)" = "$head" ] \
			&& remote=pushed \
			|| remote="ahead$(git -C "$wt" rev-list --count "origin/$branch..HEAD" 2>/dev/null)"
	else remote=no-remote; fi

	pr=$([ -n "$branch" ] && jq -r --arg b "$branch" \
		'.[] | select(.head==$b) | "#\(.number)/\(.state)"' "$prs" 2>/dev/null | head -1)
	[ -z "$pr" ] && pr="-"

	last="-"; last_ts=0
	if [ "$chat_lookup_ok" = yes ]; then
		if [ -s "$conv_transcripts" ]; then
			# Escape regex metacharacters in $wt, then match only when delimited on both
			# sides so /tmp/wt does not false-match /tmp/wt-r37, while matching JSON-escaped
			# quotes (\"), plain quotes, slashes, spaces, or end-of-line.
			wt_re=$(printf '%s' "$wt" | sed 's/[][\.^$*+?(){}|]/\\&/g')
			while IFS= read -r tpath; do
				if grep -q -E -- "(^|[^A-Za-z0-9_./-])${wt_re}(/|\"|\\\\|'|[[:space:]]|$)" "$tpath" 2>/dev/null; then
					ts=$(stat "${stat_fmt[@]}" "$tpath" 2>/dev/null | awk '{print $1}')
					if [ -n "$ts" ] && [ "$ts" -gt "$last_ts" ] 2>/dev/null; then
						last_ts="$ts"
					fi
				fi
			done < "$conv_transcripts"
			if [ "$last_ts" -gt 0 ] 2>/dev/null; then
				last=$(fmt_day "$last_ts" 2>/dev/null || echo "-")
			fi
		fi
		recent=$([ "$last_ts" -gt 0 ] 2>/dev/null && [ $(( (now - last_ts) / 86400 )) -le 4 ] && echo yes || echo no)
	else
		last="unknown"
		recent="unknown"
	fi

	case "$dirty" in wip:*) bucket=hold-wip ;; *)
		case "$pr" in */open|*/draft) bucket=hold-open-pr ;; *)
			if [ "$recent" = yes ] || [ "$recent" = unknown ]; then bucket=verify-recent-chat
			elif [ "$merged" = YES ] || [ "$pr" != "-" ]; then bucket=safe
			else bucket=review; fi ;;
		esac ;;
	esac

	printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" \
		"$size" "$age" "$merged" "$dirty" "$remote" "$pr" "$last" "$bucket" "$wt"
done | sort -t$'\t' -k1,1 -rh
