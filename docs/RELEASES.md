# What may reach DEV and PROD

| Release from | DEV + test | PROD |
|---|---|---|
| Tag `vX.Y.Z-rc.N`, any branch | yes | never, not even with `force` |
| Tag `vX.Y.Z`, commit is on `main` | yes | yes, according to the app's setting |
| Tag `vX.Y.Z`, commit is not on `main` | yes | no |
| Branch, commit or pull request | yes | no |

The `v` is optional. The reason for "DEV only" is shown on the release (`dev_only`). `main` can be changed with
`DEPLOYZ_PROD_BRANCH`.

- **Automatic:** deployz deploys new tags of both kinds. If several arrive at once, the newest final and the newest rc
  version, the final one first. A waiting test runs before the next release replaces DEV.
- **Same commit:** first `v1.2.0-rc.1`, then `v1.2.0` is one release, deployed and tested again under the final tag.
- **Tagged too early:** if the commit was not on `main` during the build, create the release again with the same tag
  after merging.
- **Rollback** to versions that already ran in PROD stays possible.
- **Approval:** new apps wait for approval before PROD (dashboard, or API with the role `promote`).

The rule is only as strong as the protection on the Git platform: protect `main` and the tags `v*`. An account that may
push to `main` and tag can create a PROD candidate; the real gate is approval plus tokens without `promote`.
