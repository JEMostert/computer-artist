# Parallel Linux game tests

`ca env game` starts one trusted host build on a fresh [private KWin desktop](ENVIRONMENTS.md).
Each name gets its own Wayland display, seat, clipboard, bus, window names, XDG
directories, game HOME, temporary files and results. Games use the host's drivers
and compete for GPU memory and time. There is no GPU reservation or filesystem
sandbox. Use separate build directories if the games write beside their executables.

This opt-in test harness requires Linux, a systemd user session, KWin and a matching
Computer Artist plugin. Build the private copy with `scripts/build-plugin.sh` or
pass `--plugin /absolute/path/to/computerartist.so` before the name. No changes
to the running desktop are needed. Containers and Linux boxes use other workflows.

## Two builds

Run from the checkout with the project Python environment active. Replace the
directories and executables below with two native Wayland builds. These example
flags are for Godot. Use a fresh name per run. Each command waits for startup
and leaves that game running until you stop the environment.

```bash
set -eu
run="game-$(date +%s)-$$"
a="$run-a"
b="$run-b"
./ca env game --cwd ./build-a "$a" -- ./game --display-driver wayland --audio-driver Dummy
trap './ca env stop "$a"' EXIT
./ca env game --cwd ./build-b "$b" -- ./game --display-driver wayland --audio-driver Dummy
trap './ca env stop "$a"; ./ca env stop "$b"' EXIT

./ca --environment "$a" key --window game Left --duration 1 &
first=$!
./ca --environment "$b" key --window game Right --duration 1 &
second=$!
wait "$first"
wait "$second"
./ca --environment "$a" observe --window game
./ca --environment "$b" observe --window game
```

Run the block in a Bash script so the exit trap stops both services. Keep
`--environment` on every action. The default seat there belongs to that private
desktop. The command binds the window as `game` and returns its ID, application
log, home, open GPU devices and results path. Games can write test artifacts to
`$CA_GAME_RESULTS`. Check those files or observations for the expected outcome.
A key command alone only confirms dispatch. Logs, saves and results survive
`ca env stop NAME`. A stopped name is still reserved. Use a new name next time.

## Live Godot proof

With a Wayland and Vulkan capable Godot 4 build on PATH, run the following
explicitly on a GPU test machine.

```bash
scripts/build-plugin.sh
python3 tests/integration/check_games.py --godot /usr/bin/godot
```

The [proof](../tests/integration/check_games.py) copies a [small project](../tests/integration/godot)
twice with different build markers and identical save names. It checks private
save contents and paths, Godot's Wayland driver, hardware Vulkan adapter and
a common open GPU device. Two workers click different targets and hold opposite
arrow keys. Each game must report exactly its own click, key press and release,
the expected player position and overlapping hold times. The final JSON includes
the adapter, overlap, logs and results paths. Each results directory keeps
`result.json` and `frame.png`. Both services stop on completion or test failure.

## Limits

- Launch the game directly. A launcher handing off to another PID, multiple
  toplevel windows, XWayland, unavailable input or an unverified desktop fail
  startup. Use `--timeout SECONDS` for slow builds (default 60, maximum 900).
  Inspect `ca env logs NAME` on failure. Never retry on the user's desktop.
- Startup requires an open DRM render node or numbered NVIDIA GPU device
  in the game process's readable `/proc/PID/fd`. This checks device access.
  Confirm the actual renderer in each game, as the Godot proof does.
- This exercises ordinary window clicks and keyboard input. Raw devices,
  controllers, pointer lock and private audio are outside the proof. Only run
  trusted builds that use the provided display and respect the private paths.
- The live proof is separate from the unit suite. Passing unit tests alone
  leaves GPU sharing and input delivery unverified.
