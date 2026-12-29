# Test on local relays

Rehearse publishing on loopback before you touch real relays. Use a throwaway key, never the saved identity.

**Put all the commands in one script.** Many harnesses start a fresh shell for each command. Then the settings below are lost, and `nak` and `ngit` go back to real keys and relays.

## Start a relay

```sh
nak serve --hostname 127.0.0.1 --port 10547 < /dev/null > relay.log 2>&1 &
RELAY_PID=$!
curl -s -o /dev/null --retry 20 --retry-delay 1 --retry-connrefused http://127.0.0.1:10547/
```

Keep `< /dev/null`: with an open stdin pipe, `nak serve` never listens. Events live in memory and disappear when it stops. Stop only the processes you started, with `kill "$RELAY_PID"`.

## Make a throwaway key

```sh
umask 077
nak key generate < /dev/null > test.key
export NOSTR_SECRET_KEY=
IFS= read -r NOSTR_SECRET_KEY < test.key
```

## What to rehearse

- **Missing writes and stale copies:** start a second relay on another port, publish to one of them and [read back](nak.md#read-back) from both.
- **NIP-42 authentication:** add `--auth` to `nak serve`, then compare `nak event` with `nak event --auth`.
- **Blossom uploads:** add `--blossom` and use `http://127.0.0.1:10547` as the server.
- **Static sites:** `ngit nsite publish` cannot upload to `nak serve --blossom`, which answers HTTP 500 for a file it does not have. Store the build files with `nak blossom upload` first, then [publish](nsites.md#publish) with the loopback server and relays, after the [ngit setup](#rehearse-ngit) below.

## Rehearse ngit

Start two relays with `--grasp`. Then point every default at loopback in the same shell. **If you skip any of these, `ngit` publishes to real relays.**

```sh
mkdir -p "$PWD/home"
export HOME="$PWD/home" XDG_CONFIG_HOME="$PWD/home/.config" XDG_DATA_HOME="$PWD/home/.local/share" XDG_CACHE_HOME="$PWD/home/.cache"
export GIT_CONFIG_GLOBAL="$PWD/home/.gitconfig" GIT_CONFIG_NOSYSTEM=1
A=ws://127.0.0.1:10547
B=ws://127.0.0.1:10548
export NGITTEST=TRUE NGIT_SECRET_STORAGE=file NGIT_GRASP_DEFAULT_SET="$A;$B"
export NGIT_RELAY_DEFAULT_SET="$A" NGIT_RELAY_BLASTER_SET="$A" NGIT_RELAY_SIGNER_FALLBACK_SET="$A" NGIT_RELAY_ANNOUNCEMENT_INDEXER_SET="$A"
ngit account login --nsec-file test.key --profile rehearsal --no-activate --offline
```

The profile name must differ from the real `nostr-agent` profile, so that a lost setting stops the command instead of signing with the real key. Use `ngit --signer rehearsal` and `git -c nostr.signer=rehearsal`. Pass `--grasp-server "$A" --grasp-server "$B"` to `ngit init`. The clone URLs are `http://127.0.0.1:<port>/<npub>/<repo>.git`.
