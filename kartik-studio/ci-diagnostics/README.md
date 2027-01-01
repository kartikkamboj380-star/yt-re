# CI diagnostics

Machine-readable results published by the two workflows in `.github/workflows/`:

| File | Workflow | Contents |
| --- | --- | --- |
| `engine-tests.json` | Engine unit tests | Totals and per-suite counts for `:engine:test`. |
| `android-build.json` | Android build | Totals and per-suite counts for `:app:testDebugUnitTest` and `:engine:test`. |
| `android-apk.json` | Android build | Path and size of the debug APK produced by `:app:assembleDebug`. |

The workflows force-add these files (`git add -f`) because the repository's `.gitignore` ignores
`build/`, which would otherwise also ignore `android-build.*`. The authoritative artifacts are the
GitHub Actions artifacts `kartik-studio-debug-apk` and `android-test-reports` on each run.
