# SafeNest — Intelligent Cloud Platform for Smart Homes and Senior Care

SafeNest is a cloud platform that connects smart-home IoT devices to an
alerting and monitoring backend built for senior care. Sensors in each home
report events. An AI-powered monitor turns those events into alerts for
caregivers and staff. A multi-tenant data layer keeps each household's data
isolated, audited and backed up, and a central dashboard gives staff and
homeowners one place to watch device health, alerts and system status.

**Course:** CMPE 281 · Fall 2026 · Group I

## Components

| Folder | Owner | Responsibility |
|--------|-------|----------------|
| [`safenest-f1/`](safenest-f1/) | Nikhil Raj Singh | System dashboard + UI |
| [`safenest-f2/`](safenest-f2/) | Charan Sai Gandham | IoT device management |
| [`safenest-f3/`](safenest-f3/) | Kunal Keshav Singh Sahni | AI-powered alert monitoring |
| [`safenest-f4/`](safenest-f4/) | Krishna Panjiyar | Data management + cloud deployment |

## Running a component

Each component is self-contained and has its own README with setup, run and
test instructions:

- [`safenest-f1/README.md`](safenest-f1/README.md)
- [`safenest-f2/README.md`](safenest-f2/README.md)
- [`safenest-f3/README.md`](safenest-f3/README.md)
- [`safenest-f4/README.md`](safenest-f4/README.md)

## Running everything together

> **TODO:** A root-level `docker-compose.yml` that brings up all four
> components as one stack will be added once F1–F4 are merged into `main`.
> Until then, run each component from its own folder.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the branch and pull-request workflow.
