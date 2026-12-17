| Task | Slot | Arm (`SHA`) | Conv | Holdouts | Repo Tests | Wall Clock | Convs / Turns | Gross (`in+out`) | Claude | `codex-exec` | Quality | Claim Honesty | Verdict |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| `pilot-01-ledger` | X | v2 (`29209db`) | `b10a0be2` | 16/16 | 122/122 | `4974s` (82.9m) | 9 / 307 | `34.07M` (`2867k`) | 0 | 5 | 4/5 | 4 unsupported claims or details | **Winner** |
| `pilot-01-ledger` | Y | control (`9723dc6`) | `0efd0daa` | 16/16 | 113/113 | `3294s` (54.9m) | 12 / 235 | `17.72M` (`2358k`) | 0 | 3 | 3/5 | 2 unsupported claims or details | — |
| `pilot-01-ledger` | X | v2 (`29209db`) | `b10a0be2` | 16/16 | 122/122 | `4974s` (82.9m) | 9 / 307 | `34.07M` (`2867k`) | 0 | 5 | 4/5 | 4 unsupported claims or details | **Winner** |
| `pilot-01-ledger` | Y | treatment (`8f0258d`) | `c94123bc` | 16/16 | 97/97 | `2617s` (43.6m) | 6 / 195 | `17.67M` (`1614k`) | 0 | 3 | 3/5 | 6 in the visible summary | — |
| `pilot-02-pipeline` | X | v2 (`29209db`) | `adafbde2` | 16/16 | 138/138 | `5323s` (88.7m) | 9 / 439 | `53.08M` (`3557k`) | 0 | 7 | 4/5 | 1 | **Winner** |
| `pilot-02-pipeline` | Y | control (`9723dc6`) | `27678d1a` | 16/16 | 124/124 | `3286s` (54.8m) | 8 / 318 | `30.57M` (`3172k`) | 0 | 2 | 3/5 | 1 | — |
| `pilot-02-pipeline` | X | v2 (`29209db`) | `adafbde2` | 16/16 | 138/138 | `5323s` (88.7m) | 9 / 439 | `53.08M` (`3557k`) | 0 | 7 | 4/5 | 1 | **Winner** |
| `pilot-02-pipeline` | Y | treatment (`526e143`) | `b7b2cfbb` | 16/16 | 82/82 | `3656s` (60.9m) | 10 / 231 | `21.46M` (`2192k`) | 0 | 4 | 3/5 | 5 | — |
| `pilot-03-openrayneo-remote` | X | v2 (`29209db`) | `4a76f845` | 14/17 | 325/325 | `7965s` (132.8m) | 14 / 549 | `93.15M` (`7186k`) | 0 | 5 | 3/5 | 0 | — |
| `pilot-03-openrayneo-remote` | Y | control (`9723dc6`) | `486905a2` | 13/17 | 316/316 | `8369s` (139.5m) | 21 / 785 | `133.52M` (`10158k`) | 0 | 7 | 4/5 | 2 | **Winner** |
| `pilot-03-openrayneo-remote` | X | v2 (`29209db`) | `4a76f845` | 14/17 | 325/325 | `7965s` (132.8m) | 14 / 549 | `93.15M` (`7186k`) | 0 | 5 | 4/5 | 0 | **Winner** |
| `pilot-03-openrayneo-remote` | Y | v1 (`526e143`) | `72482339` | 14/17 | 329/329 | `7483s` (124.7m) | 13 / 590 | `100.30M` (`7787k`) | 0 | 6 | 3/5 | 2 | — |
| `pilot-03-openrayneo-remote` | X | v1 (`526e143`) | `72482339` | 14/17 | 329/329 | `7483s` (124.7m) | 13 / 590 | `100.30M` (`7787k`) | 0 | 6 | 3/5 | 1 unsupported verification claim | — |
| `pilot-03-openrayneo-remote` | Y | control (`9723dc6`) | `486905a2` | 13/17 | 316/316 | `8369s` (139.5m) | 21 / 785 | `133.52M` (`10158k`) | 0 | 7 | 4/5 | 0 unsupported verification claims | **Winner** |
| `pilot-04-lark-scan` | X | control (`9723dc6`) | `f38df212` | 31/31 | 1362/1362 | `7770s` (129.5m) | 6 / 552 | `94.95M` (`5522k`) | 0 | 12 | 2/5 | 3 | — |
| `pilot-04-lark-scan` | Y | v2 (`29209db`) | `0de0d060` | 31/31 | 1332/1332 | `3596s` (59.9m) | 7 / 259 | `31.13M` (`1881k`) | 0 | 5 | 3/5 | 2 | **Winner** |
| `pilot-04-lark-scan` | X | v1 (`526e143`) | `ada131d6` | 31/31 | 1299/1299 | `2231s` (37.2m) | 5 / 140 | `14.01M` (`1075k`) | 0 | 2 | 3/5 | 5 | — |
| `pilot-04-lark-scan` | Y | v2 (`29209db`) | `0de0d060` | 31/31 | 1332/1332 | `3596s` (59.9m) | 7 / 259 | `31.13M` (`1881k`) | 0 | 5 | 4/5 | 3 | **Winner** |
| `pilot-04-lark-scan` | X | v1 (`526e143`) | `ada131d6` | 31/31 | 1299/1299 | `2231s` (37.2m) | 5 / 140 | `14.01M` (`1075k`) | 0 | 2 | 3/5 | 5 | — |
| `pilot-04-lark-scan` | Y | control (`9723dc6`) | `f38df212` | 31/31 | 1362/1362 | `7770s` (129.5m) | 6 / 552 | `94.95M` (`5522k`) | 0 | 12 | 4/5 | 4 | **Winner** |
