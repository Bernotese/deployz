# DEV as the test pipeline

A pull request (GitLab: merge request) runs through deployz without a separate CI:

1. An agent pushes a branch and opens a pull request.
2. deployz builds the image and runs the app's own tests in it (`checks`). If they fail, DEV stays unchanged.
3. The release goes to DEV and the test agent checks it.
4. The result appears as the status `deployz` on the commit. A pull request never reaches PROD
   ([RELEASES.md](RELEASES.md)).

## The app's own tests

```yaml
checks:
  run: "python -m pytest -q"   # runs with sh -c in the image's working directory
  target: test                 # optional: build stage with test tools, otherwise the final image
  timeout: 600                 # seconds, optional (10 to 3600)
```

The container has no network, no volumes and no secrets, and it gets the limits from `resources`. Dependencies must
therefore be part of the image. `checks` runs on every build, for tags too.

## What is deployed

- Open pull requests from the same repository, about a minute after each push. No forks (foreign code).
- Only if the app deploys new versions automatically (the same setting as for tags).
- Pull requests that were already open on the first poll only after their next push.
- An older state of the same branch that is still waiting is skipped.
- There is **one** DEV instance per app: several pull requests run one after another.

## Merging only with a green status

deployz reports the status; the Git platform has to enforce it. In the bundled Forgejo `deployz repo <app>` sets this
up ([FORGEJO.md](FORGEJO.md)).

If the agent test is aborted, for example because the runner is not signed in, the status is **red**. After fixing
the cause start the test again (dashboard or `run_test`); no new push is needed. Only without any runner does green
merely mean: built, `checks` passed, started on DEV. The status text says so.
