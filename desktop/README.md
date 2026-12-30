# Hoploom desktop preview

This developer build opens the packaged Hoploom UI in a single system WebKit
window on **macOS 14 or newer, Apple Silicon**. It includes a private CPython
runtime and installs the same arm64 wheel as the CLI. A working checkout,
Node.js and a separate Python installation are only needed for development.

## Build and check

Use an arm64 Mac with Xcode command line tools, Python 3.13, a Rust toolchain
and the package's development environment. From the repository root, start
with a clean distribution directory containing only the target release.

```bash
ssh-server-manager/.venv/bin/python -m build --outdir ssh-server-manager/dist ssh-server-manager
python3.13 desktop/build.py ssh-server-manager/dist/*.whl --output "$HOME/Downloads/Hoploom.app"
python3.13 desktop/verify.py "$HOME/Downloads/Hoploom.app"
```

Choose a new output path. The builder refuses to replace an existing app.
It downloads a pinned standalone Python archive, verifies its SHA-256 hash
and installs only the binary wheels listed in
[the dependency lock](requirements-macos-arm64.txt). Supply a local
`--python-archive PATH` and `--dependencies DIRECTORY` for an offline build.
The builder checks the Python package, native extension and bundle versions
and applies an ad-hoc signature.

The verifier moves a copy to a path containing a space, uses disposable
inventory and SSH paths, starts a separate browser service and checks the
private session, rejected requests, process shutdown and signature. Its
WebKit smoke test verifies the Hosts view and a failed startup. A build agent
without a graphical session can pass `--headless` to skip the window tests.
Use the verifier for isolated testing. Opening the app normally uses your
existing Hoploom profile, host keys and OS vault.

## How the window works

The child binds its own IPv4 loopback socket. A pipe carries a one-time
launch proof and tells the child when its owner exits. WebKit sends the proof
in the first request header. The window uses a nonpersistent data store and
rejects outside navigation. Closing the last window shuts down its own child.
`hoploom ui --status` and `--stop` continue to address the browser service.

The window offers native file selection for uploads and a Save dialog for
downloads to a new destination. The SSH key picker remains in the web UI.
Use the browser UI for passkeys. Existing master-password protection applies
in both clients. Reopen the window if its session expires.

## Checks before public distribution

- Verify first launch, upgrade, rollback and removal on a clean Mac. Confirm
  that removing the bundle preserves user data and that no child remains.
- Exercise Keychain prompts, reveal checks, host trust, uploads, download
  cancellation, file collisions and large transfers with an authorized test host.
- Review third-party licenses, sign all nested code and the app with Developer
  ID, enable the hardened runtime, notarize, staple and test a quarantined
  download. Verify the release checksums and update path.
- Validate Windows and Linux packaging, native webviews and shutdown separately
  before advertising desktop installers for either platform.

The [0.14 roadmap](../ssh-server-manager/docs/roadmap-0.14.zh-CN.md) tracks which
features ship through the existing package channels.
