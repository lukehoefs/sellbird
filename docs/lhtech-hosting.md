# LHTech Sales: hosting one instance per client

This fork of Sellbird (AGPL-3.0, upstream `ethanplusai/sellbird`) runs one container per client at `<client>.sales.lukehoefs.tech` on Coolify. The source of everything clients run is public at https://github.com/lukehoefs/sellbird (branch `lhtech`), as the AGPL requires.

## What the fork changes

| Change | Files |
|---|---|
| `gateway` brain provider: OpenAI-compatible API (ai.lthops.tech), one key per instance | `sellbird/gateway.py`, `brain.py`, `config.py`, `state.py` |
| `SELLBIRD_BRAIN_PROVIDER` pins the provider over `sellbird.yaml` | `config.py` |
| `SELLBIRD_PUBLIC_HOST`: dashboard answers to that host over HTTPS behind the proxy | `dashboard_auth.py`, `dashboard.py` |
| Hosting image and entrypoint | `Dockerfile.lhtech`, `docker/lhtech-entrypoint.sh` |
| Image build to `ghcr.io/lukehoefs/sellbird:lhtech` | `.github/workflows/lhtech-image.yml` |
| `leadocean` discovery provider (company search); `SELLBIRD_DISCOVERY_PROVIDER` picks the default | `sellbird/collectors/leadocean.py`, `discover.py`, `config.py`, `cli.py` |

Each change is off unless its environment variable is set, so a plain checkout behaves exactly like upstream.

## Per-client environment (Coolify)

| Variable | Example |
|---|---|
| `SELLBIRD_PUBLIC_HOST` | `acme.sales.lukehoefs.tech` |
| `SELLBIRD_GATEWAY_URL` | `https://ai.lthops.tech/v1` |
| `SELLBIRD_GATEWAY_KEY` | that client's gateway key |
| `SELLBIRD_GATEWAY_MODEL` | a model id the gateway serves |
| `LEADOCEAN_API_KEY` | that client's (or LHTech's) LeadOcean key |
| `SELLBIRD_DISCOVERY_PROVIDER` | `leadocean` |
| `SMTP_*`, `IMAP_*`, verifier keys | per client; see `.env.example` |

Coolify domain: `https://acme.sales.lukehoefs.tech`, port `5555`. Mount a persistent volume at `/srv/sellbird`, which holds config, training, prompts, skills and the database.

## First start

1. Open the container's logs. The dashboard prints `https://<host>/#token=...`; that link signs you in. Keep it private.
2. Train it from a terminal in the container: `sellbird train https://client-site.com`, then `sellbird signals --confirm free`.
   Find companies with `sellbird discover` (LeadOcean when `SELLBIRD_DISCOVERY_PROVIDER=leadocean`); `--estimate` first shows the searches it will run.
3. The heartbeat starts on its own within a minute of training. To keep it off, create `/srv/sellbird/data/heartbeat.off`.
4. Sending stays behind Outbox approval until someone turns on autopilot in the dashboard.

## Merging upstream

```
git fetch upstream && git merge upstream/main
```

Conflicts, if any, are limited to the files in the table above.
