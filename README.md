# Omniverse

Installation scaffolding for the **NVIDIA Omniverse DSX Blueprint for AI Factories**.

This repo bootstraps a machine so it can run the reference implementation published
at <https://github.com/NVIDIA-Omniverse-blueprints/omniverse-dsx-blueprint-for-ai-factories>.

## Quick start

```bash
./install.sh
```

The installer:

1. Verifies hardware / OS prerequisites (`scripts/check-prereqs.sh`).
2. Installs system dependencies where missing (`scripts/install-deps.sh`).
3. Clones the upstream DSX Blueprint into `./blueprint/`.
4. Prints next steps for running the Kit app and web portal.

After install, see `blueprint/README.md` for running the Kit app and web
frontend. A template for the NVIDIA API key lives in `.env.example`.

## System requirements

| Component | Minimum                                 |
|-----------|-----------------------------------------|
| GPU       | NVIDIA RTX Pro 6000 Blackwell           |
| Driver    | 570.169 or newer                        |
| RAM       | 64 GB DDR5                              |
| Disk      | 1 TB NVMe                               |
| OS        | Ubuntu 22.04 / 24.04 or Windows 10 / 11 |

## Layout

```
.
├── install.sh              # top-level installer
├── scripts/
│   ├── check-prereqs.sh    # hardware / software checks
│   └── install-deps.sh     # apt + nodejs + docker + NVIDIA Container Toolkit
├── .env.example            # NVIDIA_API_KEY placeholder
└── blueprint/              # populated by install.sh (git-ignored)
```
