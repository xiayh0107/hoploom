# Choose a task

[Install Hoploom](installation.md) and run `hoploom doctor` on the device
that will connect. A successful check here covers the local setup only.
Use [Quickstart](quickstart.md) for the full CLI and Web UI steps. The
example aliases below belong to a disposable lab. Substitute only authorized
targets whose host keys you have verified.

## Import personal hosts

**When** you already use `ssh home` or `ssh backup`, bring both aliases
into a single inventory and verify one login.

**Shortest path** in Hosts is **Import personal hosts → Preview → Import hosts**.
Review `home`, choose its saved identity or keep the SSH default, then select
**Run check**. In a terminal, review the preview before applying.

```bash
hoploom server import
hoploom server import --apply
hoploom server test home --json
```

**Result** is an online observation for `home`. The second host remains
unchecked until requested. The original SSH config stays unchanged.

## Add a GPU node

**When** a cluster has several similar nodes, give each an alias and a shared
tag so that an Agent can confirm the intended target.

**Shortest path** in Hosts is **Add a GPU node → Tags → Save host**.
Use `gpu01` and tag `lab`. Check the named node before running work.
If the nodes were already imported, edit them. The CLI replaces the tag set,
so preserve any other tags that should remain.

```bash
hoploom server edit gpu01 --tag lab
hoploom server edit gpu02 --tag lab
hoploom env list --json
hoploom server test gpu01 --json
```

**Result** is two profiles under **lab** and a check result for `gpu01`.
A successful SSH test does not establish GPU availability. Request the
relevant [service check](plugins.md) separately.

## Connect through a bastion

**When** the production network requires an intermediate login, verify each
hop and keep its credentials separate.

**Shortest path** in Hosts is **Connect through a bastion**. Save `bastion`
first. Add `prod-db` with `bastion` in **Jump hosts**. For existing aliases
review **Route** and test each hop in order. Stop on the first failure.

```bash
hoploom server test bastion --json
hoploom server test prod-db --json
hoploom connect prod-db
```

**Result** is a verified route through `bastion`. Only the final command
opens an interactive session. Verify changed fingerprints independently.

## Reproduce the three examples

From a development checkout with test dependencies and a working OS vault
backend, run the [first connection lab](validation.md#first-connection-lab).

```bash
.venv/bin/python tests/manual/first_success.py
```

The lab creates all six aliases, temporary keys, a trusted host file and an
isolated inventory. All SSH servers listen on loopback and refuse interactive
shells. The lab checks each login, including the forwarded route. It cleans
up on exit and reports only stage names, timing, outcomes and environment
versions. No external machine, production alias or real credential is needed.
