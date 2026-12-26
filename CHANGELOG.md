# Changelog

## 0.2.1

`status` tells you how to recover after an interrupted `guard`.

- If it says `interrupted`, run `guard` to finish or `undo` to clean up. A missing or damaged original is reported as `broken`. `path` skips broken browsers and prints an absolute path.
- `status --warn` compares the actual port count before rounding. Missing measurements and unreadable registration records now give an error. Usage errors respect `--json`.
- If the sandbox check takes longer than 10 seconds, `run` exits with code 3 without starting your command.
