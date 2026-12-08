# CI and fork development

## One branch with all CI

`dev/ci` is the permanent development baseline in
[`mbalous/BMW-NBT-Emulator`](https://github.com/mbalous/BMW-NBT-Emulator/tree/dev/ci).
It starts at the completed CI stack tip, so it contains the platform work and
**all** workflows without merging any draft PR into `main`.

Create future feature branches from it and target development PRs at `dev/ci`.
Normal CI runs on every branch push and on PRs regardless of base branch.
Push and PR runs are intentionally separate, so an open PR can have both.
Draft review branches remain focused on their individual layers.

| Draft review layer | Branch | PR base |
|---|---|---|
| Platform foundation | `feat/windows-linux-support` | `main` |
| Windows/Linux builds and tests | `ci/platform-build-tests` | `feat/windows-linux-support` |
| Sanitizers | `ci/native-sanitizers` | `ci/platform-build-tests` |
| Static analysis and these docs | `ci/static-analysis` | `ci/native-sanitizers` |

`dev/ci` is not another stack member or a request to merge these PRs.
The repository default branch remains unchanged.

## Checks and boundaries

| Check | Coverage | Policy |
|---|---|---|
| Build (linux/windows) | Normal/native QNX guest adapters, platform renderer, ring harness | Blocking |
| Test (linux/windows) | Python unit tests, synthetic IFS, Unicorn clock adapter, normal guest ELF/ABI, ring contract, renderer stdio/socket E2E | Blocking |
| Sanitizers (address) | Linux ring harness and real renderer E2E with ASan and UBSan, including default leak checks | Blocking |
| Sanitizers (thread) | Linux ring harness with TSan | Manual, advisory |
| Workflow lint | actionlint and ShellCheck, including the compiler wrapper | Blocking |
| Native static analysis | Linux host/harness compilation database and focused clang-tidy correctness checks | Advisory findings; setup/capture/configuration failures block |

Linux uses GCC on Ubuntu 24.04; Windows uses Zig's GNU target on Windows Server
2022. Python is 3.12; Python CI packages are pinned in
`.github/requirements-ci.txt`. Guest and Windows compilation use native Zig
0.15.2 through an explicit `NBT_ZIG` path. Linux diagnostics use Clang/LLVM 18
from the runner's distribution repositories; installed package versions remain
visible in job logs, but runner images and apt package revisions are not immutable.

Windows setup downloads the documented ANGLE 2026-10-25 x64 release and verifies
its SHA-256 before extracting headers, import libraries, and runtime DLLs.
Linux E2E uses Xvfb and Mesa software rendering. These tests exercise real GLES
calls but do not validate physical GPUs, desktop interaction, WHPX/KVM, QEMU
boot, authorized firmware, phone hardware, or online map services.

Source-oriented sparse checkouts avoid inherited binaries, firmware, shader
caches, and bundled compilers. LFS downloading is disabled. Builds produce fresh
binaries; test jobs download only the corresponding artifact from the same
workflow run. Tar preserves Linux executable modes. Artifacts expire after seven
days and contain only explicit project outputs or diagnostic logs, not the
workspace or proprietary assets.

No test failure is hidden. Windows-specific skips already present
in the suite remain visible. `tools/test_native_sports_contract.py` is excluded
because it requires an exact proprietary HMI binary; synthetic repacking and
clock tests do not require firmware. The normal guest ELF test does not certify
the optional native guest's different export contract.

## Running and diagnosing CI

Push a branch descended from `dev/ci` to run the automatic workflows. Consult
each job's summary and seven-day log artifacts. Individual test commands use
`.github/scripts/run.py` to preserve output and nonzero exits and terminate the
owned process tree on timeout. A test failure does not prevent independent
eligible suites in that job from running.

The workflows also expose manual dispatch. GitHub only exposes workflow dispatch
once the workflow exists on the default branch. Before that, opt into TSan by
pushing the desired commit to a fresh `diagnostics/tsan/<name>` branch. This runs
the ordinary checks plus the advisory thread job; it does not change `main` or
require privileged events/secrets. Scheduled runs are intentionally deferred.

Sanitizers instrument the existing host/harness builds through a CI-only `CC`
wrapper, not a second source list. ASan/UBSan and TSan run separately; the
freestanding QNX guest is not instrumented. No leak/race suppressions or blanket
error recovery are installed. Linux DMA control words and the simulated guest
use matching lock-free acquire/release operations, preserving the guest wire
layout and allowing TSan to check payload ownership between the host threads.
This does not instrument the actual QNX guest or validate QEMU-backed DMA.

clang-tidy captures actual host/harness compile commands using Bear and appends
both builds to the database. Nested Clang `-cc1` frontend captures are removed;
the raw and driver-only databases are retained. Configuration, database coverage,
and fatal compiler diagnostics are checked separately from advisory findings.
Generic Annex K API-replacement recommendations are excluded; the selected
checks focus on correctness rather than replacing every `memcpy`/`memset`.
Findings cause the analysis step to fail visibly but
do not block the job. Inspect the retained log to distinguish findings from tool
execution errors. Windows-only source and QNX guest code are not represented as
analyzed.

### CI findings fixed in the platform foundation

- Both platform builds and their complete applicable test suites pass, including
  the optional native guest build and real renderer E2E tests.
- CI originally exposed a Windows failure in
  `test_runtime_platform.PlatformTests.test_linux_executable_paths_do_not_select_windows`
  because mocking `WINDOWS=False` left the real Windows Python executable in the
  fixture. The test now supplies a Linux interpreter path and a competing
  `pythonw.exe` fixture, without changing correct runtime executable selection.
- CI also exposed concurrent plain control-word accesses between Linux
  `dmaring.c:glh_dma_mem_read` and `ring_harness.c:g_publish`. The platform
  foundation now uses atomic header accesses and matching simulated-guest
  publication. Bounds, the write whitelist, Windows process-memory operations,
  and bulk payload copies remain unchanged. The ring checks also cover unaligned
  header reads and reads spanning the header/payload boundary.
- ASan/UBSan ring and renderer tests pass with leak checks enabled. The explicit
  TSan ring diagnostic now passes without suppressions. Its policy remains
  advisory.

Hosted evidence:
[platform fixes](https://github.com/mbalous/BMW-NBT-Emulator/actions/runs/48186754167),
[ASan/UBSan and TSan](https://github.com/mbalous/BMW-NBT-Emulator/actions/runs/48186754229),
[static analysis and workflow lint](https://github.com/mbalous/BMW-NBT-Emulator/actions/runs/48186754196).
These observations describe those commits, not a promise that future CI is green.

## Integrating upstream fixes

Keep fork `main` aligned with `DAviS0d/BMW-NBT-Emulator:main`, without fork-only
development commits. Do not merge the draft stack or enable auto-merge until
explicitly authorized.

For ongoing work, `dev/ci` is a stable integration branch. Fetch upstream and
merge its `main` into `dev/ci` in a clean owning worktree, resolve conflicts, let
all CI run, and push normally. This preserves downstream development history.
Advance fork `main` only by fast-forward when it has no fork-only divergence.
No force-push of `main` or `dev/ci` is part of this workflow.

For the separate draft review stack:

1. Record remote tips and each layer's old parent. Merge updated upstream `main`
   into the feature foundation, preserving its already published merge history.
2. Rebase only each CI layer's own commits onto its updated parent, bottom to
   top. Use `git rebase --onto <new-parent> <old-parent> <layer>` with verified
   fork points so platform/lower-layer commits are not replayed.
3. Before preparing rewrites, record each layer's own remote SHA. Push with
   `--force-with-lease=refs/heads/<layer>:<recorded-sha>`; on concurrent changes,
   reconcile and restart rather than replacing the lease over an older rewrite.
4. Preserve native stack identity and complete membership, including merged
   members if upstream integration later changes their state. Verify PR bases,
   remote heads, and CI. Do not unstack merely to synchronize.

Review-stack restacking does not authorize resetting `dev/ci`. Fast-forward it
to an updated tip only while ancestry permits. Once it has independent work or
the review stack was rewritten, explicitly reconcile changes instead of
overwriting development. Upstream fixes can continue to arrive through normal
merges independently of draft-stack rebases.

When upstream eventually integrates the platform work, inspect its actual merge
result (including squash/rebase differences) before choosing new PR bases.
Replay only still-unmerged CI/development changes, not already integrated
platform commits. Landing or upstream submissions require a separate request.
