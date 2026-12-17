# Reference environment

The exact environment in which InfraAgent's reported results were produced.
Figures measured on a production examination machine; identifiers removed.

Anything measured on different hardware should say so, because several of the
findings below are properties of this class of machine rather than of the
software.

## Host

The examination "servers" are laptops, selected for portability across roughly
seventy sites rather than for throughput.

| | |
| --- | --- |
| Machine | HP ProBook 440 14-inch G11 (DMI chassis type 10, notebook) |
| CPU | Intel Core Ultra 7 155U |
| Topology | 12 cores / 14 threads — 2 performance cores with SMT, 10 efficiency cores |
| Frequency | 400 MHz – 4.8 GHz |
| Cache | L2 10 MiB (5 instances), L3 12 MiB |
| Governor | `powersave` |
| Memory | 15.8 GB, 4 GB swap |
| Storage | 954 GB NVMe; 98 GB LVM root, 36% used |
| OS | Ubuntu 24.04.2 LTS, kernel 6.8.0-139-generic |
| Network | one wired interface up; Wi-Fi down |
| Battery | 56 Wh, 36 cycles, no measurable capacity loss, held at 88% on AC |

Two consequences matter for anyone reproducing this work.

**The hybrid core topology breaks aggregate CPU alerting.** Ten of the twelve
cores are efficiency cores. Synthetic load distributes across them, so
`avg(rate(node_cpu_seconds_total{mode="idle"}[1m]))` over 14 logical CPUs stays
low while performance cores are saturated. A conventional 85% threshold never
fires on this hardware. The rule in `prometheus/alert_rules.yml` is calibrated
to 40% against a measured peak of roughly 49%, and **must be recalibrated for
any different processor**. The governor compounds this and has not yet been
measured as a variable.

**The battery is an integrated UPS.** Against unstable grid power, every site
has roughly two to three hours of ride-through with no additional hardware.
After a deployment cycle `ENERGY_FULL` still equalled `ENERGY_FULL_DESIGN`.

## Benchmark machine

Evaluation runs use a second, identically specified machine rather than the
production one, so that measurements are repeatable and nothing depends on an
estate being decommissioned. Differences from the reference host above:

| | Reference host | Benchmark host |
| --- | --- | --- |
| Machine | HP ProBook 440 14-inch G11 | identical |
| CPU | Core Ultra 7 155U, 14 threads | identical |
| Memory | 15,818,836 kB | 15,818,968 kB |
| Governor | `powersave` | `powersave` |
| OS | Ubuntu 24.04.2, kernel 6.8.0-139 | Ubuntu 24.04.3, kernel 6.8.0-79 |
| CBT stack | running | running |
| Inference | CPU only | CPU only |

The kernel on the benchmark host is older, and the OS point release differs.
Neither is expected to matter; both are recorded so that the claim is checkable
rather than assumed.

Latency figures depend on whether the CBT application is running during a
measurement. With it running, the number reflects deployment contention and
supports the viability claim. With it stopped, the number characterises the
model alone and supports model-to-model comparison. Every reported latency
states which.

## Co-resident workload

InfraAgent does not run alone. The measured resource figures include contention
with the examination application on the same machine:

- PHP/Apache application container
- MySQL 5.5
- Redis 6 (Alpine)

Reproducing the resource claims without a co-resident workload will produce
optimistic numbers. A representative stand-in of the same shape is the right
substitute; the application itself is not redistributable.

## Host prerequisites

Four host-level settings that the stack depends on and that no amount of
application configuration substitutes for. Each was found by a deployment
failing, not by reading the code.

| Requirement | Why |
| --- | --- |
| Ollama bound beyond loopback (`OLLAMA_HOST=0.0.0.0:11434`) | The agent runs in a container and reaches the model over the Docker bridge. The default loopback bind is unreachable from there. |
| Firewall rule for the Docker range: `ufw allow from 172.16.0.0/12 to any port 11434 proto tcp` | With `ufw` default-deny inbound, bridge traffic to 11434 is dropped silently — a timeout, not a refusal, which reads like a hung model rather than a blocked port. |
| `ufw` active, default-deny inbound | **The 0.0.0.0 bind is only safe because of this.** Without the firewall, binding Ollama to all interfaces exposes the model API to the local network. The firewall is part of the deployment, not an incidental. |
| `OLLAMA_BASE_URL` set to a reachable host address | Compose names its network after the project directory and assigns a subnet accordingly, so the host gateway is not fixed at `172.17.0.1`. The default `host.docker.internal` resolves via `extra_hosts`; override where that is unavailable. |

The agent's own configuration — the watched container, the approval timeout,
the model address and name — is read from the environment and declared in
`docker-compose.yml`. Nothing deployment-specific belongs in the code.

## Container images

Pinned by digest in `docker-compose.yml` to the exact images that produced the
reported results.

| Image | Digest |
| --- | --- |
| `prom/prometheus` | `sha256:c6b27ea434f8389bfe233fbc7be381cf50587c286e871bc842008f5a1b1908a7` |
| `prom/alertmanager` | `sha256:9e082985f56f4c8c9f724e18f2288c6708f472e56a5286b8863d080434ea065d` |
| `prom/node-exporter` | `sha256:e9cff4fc67b1818f8c97adb115b9f12c9a54b533de86765d4a0effc01b357205` |

## Model

| | |
| --- | --- |
| Model | `mistral:latest`, pulled 5 July 2026 |
| Digest | `6577803aa9a036369e481d648a2baebb381ebc6e897f2bb9a766a2aa7bfbc1cf` |
| Parameters | 7.2B |
| Format | GGUF |
| Quantisation | Q4_K_M |
| On disk | 4,372,824,384 bytes (4.4 GB) |
| Context length | 32,768 |
| Embedding length | 4,096 |
| Inference | CPU only, via Ollama |

`mistral:latest` is a moving tag, so verify the digest rather than trusting the
name:

```
ollama pull mistral
curl -s localhost:11434/api/tags | grep -o '"digest":"[^"]*"'
# expect 6577803aa9a036369e481d648a2baebb381ebc6e897f2bb9a766a2aa7bfbc1cf
```

A different digest is not necessarily wrong, but it is a different model, and
any classification result obtained with it should be reported as such.

### Second evaluation model

A larger model was evaluated to separate model capability from system
behaviour. It is an evaluation arm only; the deployed agent runs Mistral.

| | |
| --- | --- |
| Model | `llama3.1:8b`, pulled 17 December 2026 |
| Digest | `46e0c10c039e` (first 12 hex, as reported by the Ollama tags API) |
| Quantisation | Q4_K_M |
| Inference | CPU only, via Ollama, on the benchmark host |

The full digest was not recorded at pull time; `curl -s
localhost:11434/api/tags` on the benchmark host will give it, and it should be
written out in full here before the figures are cited in print.


## Known gaps

- Resource overhead was measured under light load, not during a live examination.
- The CPU governor has not been varied; `powersave` on hybrid silicon plausibly
  affects both inference latency and the utilisation signal FM-02 reads.
- Prometheus retention is 7 days on a 98 GB volume, so longer-range alert
  history was not retained.
