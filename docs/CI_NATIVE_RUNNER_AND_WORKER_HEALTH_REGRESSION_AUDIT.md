# CI Regression Triage: Native Ancillary Buffer and Worker Health Publication

## Scope

Reviewed the failed native runner protocol and authorized-retries jobs on PR #1346 at head `646973f4d1fb3818b2edc96e230fe64dc22bbbd8`.

## Finding 1: native runner test embedded a flexible-array structure

`tests/linux_runner_transport_test.c` embedded `struct cmsghdr` as a member of another structure. On Linux, `struct cmsghdr` has a flexible array member, and strict compiler flags reject this embedding with `-Werror=pedantic`.

This was a test harness portability defect, not a demonstrated production transport defect.

### Fix

Use a byte control buffer explicitly aligned for `struct cmsghdr`, address its header through a pointer, and write the passed descriptor through `CMSG_DATA()`. This follows the ancillary-data API layout without embedding a flexible-array type.

## Finding 2: worker health phase misclassified a productive cycle as idle

`WorkerSupervisor.run_cycle()` used `report.idle` to choose the health publisher's `last_cycle_phase`. The report marks a cycle idle when it processes fewer tasks than its configured maximum, even when it successfully processed one or more tasks and then found the queue empty.

Consequently a successful cycle processing one task from a larger batch was published as `last_cycle_phase="idle"` rather than `"completed"`.

### Fix

- Report `completed` whenever at least one task was processed.
- Report `idle` only when no task was processed and the cycle is idle.
- Keep `paused` for resource-guard pauses.
- Update the health publisher regression test to verify the intermediate `running` snapshot while one of two concurrently admitted cycles remains active. That intermediate snapshot is intentional; it is not a third cycle admission.

## Commits pushed

- `72e3411f7d3e3630a5b19dd6f58655b01b00c52c` — worker health phase classification
- `db53ad9880efabc9f755b56f73e89c9cab8627cc` — portable ancillary control buffer in native test
- `598e6a7fa38b50da09bfb18d8ccb7664eeec8aa2` — concurrency health test assertion

## Validation status

The previous GitHub Actions logs reproduced the failures across Linux, macOS, and Windows. The changes are committed on the PR branch. No local tests were executed during this pass, and CI results for the new head must be checked before treating the fixes as verified.
