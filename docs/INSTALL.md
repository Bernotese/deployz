# Install and test

`example.com` stands for your base domain.

## 1. Prepare

- **VM:** Ubuntu LTS, 4 vCPU / 8 GB / 100 GB or more, fixed LAN address, used for deployz only. Ports 80 and 443 free.
- **Docker:** `curl -fsSL https://get.docker.com | sh`
- **Cloudflare token:** `Zone → DNS → Edit` and `Zone → Zone → Read`, limited to your zone.
- **DNS:** the setup can create `*.example.com`. It never overwrites an existing record; if the wildcard already
  points elsewhere, change it yourself or use a subdomain such as `apps.example.com` as the base domain.
- **Git:** nothing, if you use the bundled Forgejo. For GitLab a token with the scope `api`.

## 2. Install (on the VM)

```sh
git clone https://github.com/Bernotese/deployz.git && cd deployz
sudo docker compose up -d --build
sudo docker compose exec core deployz setup
sudo docker compose exec -it runner claude auth login
```

The setup asks for the base domain, e-mail, Cloudflare token, address of the VM, allowed networks (keep the default
unless your LAN is in 172.16–31.x), Git server and dashboard password. It prints the admin token **once**.

**Update:** `git pull && sudo docker compose up -d --build`. The database is migrated on start.

## 3. Create a demo app

With the bundled Forgejo (`deployz repo demo` prints the address; the password is a deployz token with the role
`deploy-dev`):

```sh
sudo docker compose exec core deployz repo demo
git clone https://deployz.example.com/git/demo.git demo-app && cd demo-app
git checkout -b first && cp -r <deployz folder>/examples/demo-app/. . && git add -A && git commit -m "Demo"
git push origin first
```

Open a pull request, wait for the green status, merge it, then tag: `git tag v1.0.0 && git push origin v1.0.0`.

With GitLab: push the demo app to an empty project including the tag and register it in the dashboard.

## 4. Test

New apps wait for approval before PROD. For steps 3 to 6 switch the app to automatic promotion in its settings.

| # | Do | Expected |
|---|---|---|
| 1 | Open `https://deployz.example.com`, sign in | valid certificate, overview |
| 2 | Release `v1.0.0` | DEV at `demo-dev.example.com`, after the test PROD at `demo.example.com` |
| 3 | Set the secret `dev / DEMO_BUGS` to `delete,count`, publish `v1.0.1` | release is blocked, issues in the demo project, PROD stays on `v1.0.0` |
| 4 | Clear `DEMO_BUGS`, publish `v1.0.2` | issues are closed, PROD is `v1.0.2` |
| 5 | Set `prod / DEMO_BUGS` to `crash`, restart PROD, add a todo with more than 50 characters | exactly one issue from monitoring after 1–3 minutes |
| 6 | Clear the secret, publish `v1.0.3`; once live, within 10 minutes: `sudo docker stop dz-demo-prod-<blue\|green>` | `v1.0.2` is running again after 2–3 minutes |
| 7 | Tag `v1.0.4-rc.1` | DEV only, no way to PROD ([RELEASES.md](RELEASES.md)) |
| 8 | `claude mcp add --transport http deployz https://deployz.example.com/mcp --header "Authorization: Bearer <token>"`, ask Claude Code for the status | the agent controls deployz |
| 9 | `sudo docker compose down; sudo docker compose up -d` | apps and dashboard are back after 1–2 minutes |

## 5. Troubleshooting

```sh
sudo docker compose logs --since 30m core traefik runner
```

Check the output for tokens and passwords before sharing it.

- **No certificate:** read the Traefik log, check the token's permissions, run `deployz setup` again. If your router
  answers DNS queries itself, increase `DEPLOYZ_DNS_DELAY`.
- **Claude login hangs:** `docker compose logs core | grep egress` shows blocked addresses. Alternative: a file
  `runner.env` with `ANTHROPIC_API_KEY=…`, then `docker compose up -d runner`.
- **Release stays in test or the test was aborted:** read the error on the release, fix it, start the test again.
