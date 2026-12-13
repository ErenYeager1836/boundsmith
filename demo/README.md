# End-to-end demonstrations

These scripts reproduce the numbers quoted in the top-level README. They clone a real
project at a pinned commit, establish its baseline, and run boundsmith with the full
compile + build + test gate.

Both are included deliberately: one where rewrites are verified and applied, and one
where the harness **rejected** the only candidate it found. The second is the more
useful demonstration.

| Script | Project | Outcome |
| :--- | :--- | :--- |
| `run_mpc.sh` | [orangeduck/mpc](https://github.com/orangeduck/mpc) (BSD-2) | rewrites verified and applied; tests still pass |
| `run_cjson.sh` | [DaveGamble/cJSON](https://github.com/DaveGamble/cJSON) (MIT) | candidate rejected by the compile gate (C89 has no `snprintf`) |

Each script writes into `demo/workdir/`, which is gitignored. Run from the repo root:

```bash
sh demo/run_mpc.sh
sh demo/run_cjson.sh
```

They need `git`, `make`, `cmake`, `cc` and a `boundsmith` importable from `src/`.
