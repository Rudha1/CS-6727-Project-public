# Scope options: 60 vs 40 apps

Generated `2026-10-05T00:57:19Z` by `make scope-options` from `data/frame/screening.csv`.

- Allocation pool: the 300-app screening subsample, with the keyword on-device flag standing in for the confirmed claim (projection; re-run after `make screening-check` passes), 300 apps.
- Apps passing auto-screen: 1755.
- Eligibility rate among hand-screened apps: unknown — no rows screened yet; pass ELIGIBILITY=<0-1>.
- Hand-screening time per app: 5 min (SCREEN_MIN).
- Device session time per app: 45 min (SESSION_MIN).

| | n = 60 | n = 40 |
|---|---:|---:|
| Reserve | 15 | 10 |
| Apps to hand-screen | needs eligibility rate | needs eligibility rate |
| Session hours | 45.0 | 30.0 |
| Worst-case 95% MOE | ±12.7% | ±15.5% |
| Strata with < 2 apps | 13 | 13 |

## Per-stratum cell sizes

| Stratum | Pool | n = 60 | n = 40 |
|---|---:|---:|---:|
| Education · large · cloud_or_unstated | 4 | 1 | 1 ⚠ |
| Education · large · on_device | 3 | 1 | 0 ⚠ |
| Education · small · cloud_or_unstated | 33 | 6 | 5 |
| Education · small · on_device | 2 | 0 | 0 ⚠ |
| Health & Fitness · large · cloud_or_unstated | 6 | 1 | 1 ⚠ |
| Health & Fitness · small · cloud_or_unstated | 13 | 3 | 2 |
| Health & Fitness · small · on_device | 2 | 0 | 0 ⚠ |
| Lifestyle · large · cloud_or_unstated | 4 | 1 | 0 ⚠ |
| Lifestyle · small · cloud_or_unstated | 14 | 3 | 2 |
| Photo & Video · large · cloud_or_unstated | 17 | 3 | 2 |
| Photo & Video · small · cloud_or_unstated | 28 | 6 | 4 |
| Photo & Video · small · on_device | 1 | 0 | 0 ⚠ |
| Productivity · large · cloud_or_unstated | 11 | 2 | 2 |
| Productivity · large · on_device | 2 | 0 | 0 ⚠ |
| Productivity · small · cloud_or_unstated | 91 | 18 | 12 |
| Productivity · small · on_device | 18 | 4 | 2 |
| Social Networking · large · cloud_or_unstated | 2 | 1 | 0 ⚠ |
| Social Networking · large · on_device | 1 | 0 | 0 ⚠ |
| Social Networking · small · cloud_or_unstated | 5 | 1 | 1 ⚠ |
| Utilities · large · cloud_or_unstated | 4 | 1 | 1 ⚠ |
| Utilities · small · cloud_or_unstated | 32 | 7 | 4 |
| Utilities · small · on_device | 7 | 1 | 1 ⚠ |

**Below 2 apps at n = 40** (13): Education · large · cloud_or_unstated, Education · large · on_device, Education · small · on_device, Health & Fitness · large · cloud_or_unstated, Health & Fitness · small · on_device, Lifestyle · large · cloud_or_unstated, Photo & Video · small · on_device, Productivity · large · on_device, Social Networking · large · cloud_or_unstated, Social Networking · large · on_device, Social Networking · small · cloud_or_unstated, Utilities · large · cloud_or_unstated, Utilities · small · on_device.

MOE is the worst case (p = 0.5) for the overall compliance rate among resolved apps; Tier 3 apps reduce the effective n further.
