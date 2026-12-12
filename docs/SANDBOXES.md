# Local Docker Sandboxes for private KWin

`ca env sbx` opts into a separate Linux desktop in a local Docker Sandbox microVM.
It is a development environment. The desktop has its own KWin seat, clipboard and
session bus. It cannot drive applications on your existing desktop. Input separation
itself provides no security boundary.

**Verification scope.** The CLI parser, lifecycle, build archive, command forwarding
and error paths have automated tests using a simulated CLI. The live KWin workflow
below still needs verification on a machine with local Sandboxes. It targets native
Wayland applications. This workflow does not enable XWayland.

## Before starting

Use a Computer Artist Git checkout with the usual Python dependencies, Git and
the current standalone [Docker Sandboxes CLI](https://docs.docker.com/ai/sandboxes/install/).
Sign in with `sbx login`. If the daemon is stopped, run
`sbx daemon start --detach`. If Docker reports an uninitialized network policy,
review `sbx policy init --help` and choose a policy before creating a sandbox.
This setting applies to all local sandboxes. Local VMs require hardware virtualization. Docker documents
Ubuntu 24.04+ with KVM, Windows 11 with Windows Hypervisor Platform, and Apple
silicon macOS 14+. The [Linux box](../containers/linux-box/Containerfile) builds
for linux/amd64. An Arm VM needs working amd64 emulation inside the VM. Prefer
x86-64 for initial validation.

The wrapper targets the [current CLI](https://docs.docker.com/reference/cli/sbx/),
including [v0.48+ array output](https://docs.docker.com/ai/sandboxes/workflows/automation/),
`--no-input`, `--skills off` and `--static-mcp none`. Older versions can reject
flags. It does not install software on the host, start a cloud sandbox, or use the
host Docker daemon as a fallback.

## Run a desktop

From the checkout, with the project Python active, use a fresh name.

```bash
./ca env sbx doctor
./ca env sbx create demo
./ca env sbx start demo
./ca env sbx list
./ca env sbx status demo
./ca env sbx doctor demo
./ca env sbx exec demo --name editor --timeout 120 -- kwrite
./ca env sbx ca demo windows
./ca env sbx ca demo type --window editor 'Hello inside the VM'
./ca env sbx ca demo capture --window editor /home/ca/editor.png
./ca env sbx read demo /home/ca/editor.png > editor.png
./ca env sbx stop demo
```

Choose a new host filename for redirection. `read` streams raw bytes to stdout.
All paths passed to desktop commands refer to the inner Linux container. No host
directory is shared. `exec` wraps `ca env exec` inside the desktop. Use `--wait`
before `--` to check a short command's exit and log tail. A reported app location
of `host` refers to the Linux box itself. The `ca` subcommand forwards arguments
and piped stdin to `ca --environment demo ...` there, including programs and
observations. Always keep the `env sbx` prefix on the outer command. Ordinary
`ca --environment demo` targets a different namespace.

For a live smoke check, use a second fresh name. The script creates the sandbox,
opens a saved KWrite document, pastes text, checks a fresh save, decodes a PNG,
restarts the VM, compares the saved text and attempts to stop the VM on exit.
It retains the sandbox for inspection.

```bash
scripts/sbx-smoke.sh smoke
./ca env sbx status smoke
```

To resume, run `./ca env sbx start smoke`. To permanently delete the stopped VM
including the desktop, profiles, images and evidence, explicitly run
`./ca env sbx remove smoke --yes`. Export anything you need first.

## Lifecycle and failure recovery

- [Create](https://docs.docker.com/reference/cli/sbx/create/) provisions the
  built-in shell agent without a workspace path, shared skills or static MCP
  servers. Use Docker's default shell configuration without a custom kit shortcut.
  A local record under `CA_ENVIRONMENTS_DIR/.sbx` (by default the box environment
  root's `.sbx` directory) maps each name to a randomly suffixed VM name. List and
  remove operate only on those records. Keep them if you move the state directory.
- [Start](https://docs.docker.com/ai/sandboxes/usage/) puts the VM in detached
  mode. First start pipes a Git archive of the **committed HEAD** box inputs into
  [the VM's private Docker daemon](https://docs.docker.com/ai/sandboxes/workflows/development/).
  Allow disk space and network access to Docker Hub and Arch mirrors. Builds can
  take up to an hour. No host home, project mount, GPU, published port or
  privileged container is requested. Docker's own network and credential policies
  still apply. The wrapper does not change them.
- Next starts reuse the existing container and its files. Use a new sandbox to
  pick up new commits. Success requires a window list from the private compositor
  after the inner environment identity check. A failed start attempts to stop a
  VM it found stopped, preserving its data. It leaves an already running VM up.
- `doctor` calls [Docker diagnostics](https://docs.docker.com/ai/sandboxes/troubleshooting/),
  version and inventory. With a name, it also checks the desktop when the VM is
  running. A stopped VM only gets preflight checks. For authentication or KVM
  errors, inspect `sbx diagnose`. For unsupported flags, check `sbx version`.
- [Exec](https://docs.docker.com/reference/cli/sbx/exec/) can start a VM, so the
  wrapper checks inventory before forwarding commands. Avoid concurrent lifecycle
  changes through another CLI during use. Stopped, missing or unknown states
  refuse commands. No desktop operation retries on the user's session.
- If creation is interrupted, compare `sbx ls --json` with `./ca env sbx list`
  before retrying. If a VM has already been deleted externally, `remove NAME --yes`
  clears the stale record. A failed removal retains it. The
  [Docker removal command](https://docs.docker.com/reference/cli/sbx/rm/) is
  irreversible.
