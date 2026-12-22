#!/usr/bin/env bash
# Runs the documented nak and ngit recipes on loopback relays with throwaway keys.
# Needs nak, ngit, git-remote-nostr, jq, curl, python3. Usage: tests/recipes.sh
set -u

if [ -z "${RECIPES_LOOPBACK:-}" ] && command -v sandbox-exec >/dev/null; then
  export RECIPES_LOOPBACK=1
  exec sandbox-exec -p '(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))(allow network-outbound (remote unix-socket))' "$BASH" "$0" "$@"
fi

for tool in nak ngit git-remote-nostr jq curl python3; do
  command -v "$tool" >/dev/null || { echo "missing tool: $tool" >&2; exit 2; }
done

CTL=$(cd "$(dirname "$0")/../skills/nostr/scripts" && pwd)/nostrctl.py
BASE_PORT=${RECIPES_PORT:-10910}
work=$(mktemp -d) || exit 2
trap 'rm -rf "$work"' EXIT
umask 077

ok() { echo "ok    $1"; }
bad() { echo "FAIL  $1"; FAILED=1; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
refuse() { local name=$1; shift; if "$@" >/dev/null 2>&1; then bad "$name"; else ok "$name"; fi; }
same() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }

# Isolates HOME, then starts one relay per argument: "<port> [nak serve flags]"
setup() {
  mkdir "$work/$1" "$work/$1/home" && cd "$work/$1" || exit 2
  shift
  export HOME=$PWD/home XDG_CONFIG_HOME=$PWD/home/.config XDG_DATA_HOME=$PWD/home/.local/share
  export XDG_STATE_HOME=$PWD/home/.local/state XDG_CACHE_HOME=$PWD/home/.cache
  export GIT_CONFIG_GLOBAL=$PWD/home/.gitconfig GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 no_proxy=127.0.0.1
  unset NOSTR_SECRET_KEY
  FAILED=0 pids=()
  trap 'kill "${pids[@]}" 2>/dev/null; wait 2>/dev/null' EXIT
  local relay port
  for relay in "$@"; do
    # shellcheck disable=SC2086
    nak serve --hostname 127.0.0.1 --port $relay < /dev/null > "relay-${relay%% *}.log" 2>&1 &
    pids+=($!)
  done
  for relay in "$@"; do
    port=${relay%% *}
    curl -s -o /dev/null --retry 20 --retry-delay 1 --retry-connrefused "http://127.0.0.1:$port/" || { echo "FAIL  relay on port $port"; exit 1; }
  done
  # A port that was already taken would answer curl while our relay is dead
  for port in "${pids[@]}"; do kill -0 "$port" || { echo "FAIL  a relay did not start; set RECIPES_PORT"; exit 1; }; done
}

req() { nak req "$@" < /dev/null 2>/dev/null; }
has() { req -i "$1" "$2" | grep -q "$1"; }
newkey() { nak key generate < /dev/null | head -1 > "$1"; }
pubkey() { nak key public < "$1"; }

nak_recipes() (
  setup nak "$BASE_PORT --blossom" "$((BASE_PORT + 1))" "$((BASE_PORT + 2)) --auth"
  A=ws://127.0.0.1:$BASE_PORT B=ws://127.0.0.1:$((BASE_PORT + 1)) AUTH=ws://127.0.0.1:$((BASE_PORT + 2))
  newkey test.key; IFS= read -r NOSTR_SECRET_KEY < test.key; export NOSTR_SECRET_KEY
  PK=$(pubkey test.key)

  same "npub and hex convert both ways" "$(nak decode "$(nak encode npub "$PK" < /dev/null)" < /dev/null)" "$PK"

  nak event -k 10002 -t r=wss://old.example/ -t x=keep < /dev/null > first.json 2>/dev/null
  ID=$(jq -r .id first.json)
  check "publish to one relay" nak event "$A" < first.json
  check "read-back finds the event" has "$ID" "$A"
  refuse "read-back notices the missing copy" has "$ID" "$B"
  check "nak req exits 0 for a missing event" req -i "$ID" "$B"
  check "nak event exits 0 when one relay fails" nak event "$A" ws://127.0.0.1:9 < first.json
  nak event "$B" < first.json >/dev/null 2>&1
  check "republish keeps the event id" has "$ID" "$B"

  same "nak event publishes nothing from an empty pipe" "$(: | nak event -c x "$A" 2>/dev/null)" ""
  sleep 1 # created_at has one-second resolution
  req -k 10002 -a "$PK" "$A" "$B" | jq -sc 'max_by(.created_at)' > current.json
  jq -c '.tags |= (map(select((.[1] | rtrimstr("/")) != "wss://old.example")) + [["r", "wss://new.example", "write"]]) | del(.id, .sig, .pubkey, .created_at)' current.json > draft.json
  nak event < draft.json > signed.json 2>/dev/null
  check "edited event verifies" nak verify < signed.json
  nak event "$A" < signed.json >/dev/null 2>&1
  same "newest copy wins over a stale relay" "$(req -k 10002 -a "$PK" "$A" "$B" | jq -sc 'max_by(.created_at).tags')" '[["x","keep"],["r","wss://new.example","write"]]'
  jq -c '.content = "x"' signed.json | nak event > stale.json 2>/dev/null
  refuse "keeping id and sig after an edit gives an invalid event" nak verify < stale.json

  nak event -k 0 -c '{"name":"old","about":"keep"}' < /dev/null 2>/dev/null > current.json
  jq -c '.content |= (fromjson | .name = "new name" | tojson) | del(.id, .sig, .pubkey, .created_at)' current.json | nak event 2>/dev/null > signed.json
  same "profile edit keeps other fields" "$(jq -r .content signed.json)" '{"name":"new name","about":"keep"}'

  same "nak signs without a key" "$(env -u NOSTR_SECRET_KEY nak event -c x < /dev/null 2>/dev/null | jq 'has("sig")')" true
  check "relay info" nak relay "$A" < /dev/null
  check "relay probe" nak relay --nip66=open,read,nip11 "$A" < /dev/null
  refuse "relay info fails for a dead relay" nak relay ws://127.0.0.1:9 < /dev/null
  refuse "auth relay rejects a plain publish" nak event "$AUTH" < first.json
  same "probe shows a refused read only by a missing rtt-read" "$(nak relay --nip66=open,read "$AUTH" < /dev/null 2>/dev/null | jq '[.tags[][0]] | index("rtt-read")')" null
  same "probe shows rtt-read for a readable relay" "$(nak relay --nip66=open,read "$A" < /dev/null 2>/dev/null | jq '[.tags[][0]] | index("rtt-read") != null')" true
  check "auth relay accepts --auth" nak event --auth "$AUTH" < first.json

  head -c 5000 /dev/urandom > blob
  nak blossom upload -s "http://127.0.0.1:$BASE_PORT" blob < /dev/null >/dev/null 2>&1
  curl -fsS "http://127.0.0.1:$BASE_PORT/$(shasum -a 256 < blob | cut -d' ' -f1)" -o blob.back 2>/dev/null
  check "Blossom upload round-trips" cmp blob blob.back
  exit "$FAILED"
)

# The operator sends the agent a DM, the agent sees it and replies
nostrctl_recipes() (
  setup ctl "$((BASE_PORT + 3))" "$((BASE_PORT + 6)) --auth"
  A=ws://127.0.0.1:$((BASE_PORT + 3)) INBOX=ws://127.0.0.1:$((BASE_PORT + 6))
  newkey op.key; IFS= read -r OPKEY < op.key; OP=$(pubkey op.key)
  ctl() { python3 -B "$CTL" "$@" < /dev/null; }
  check "identity init" ctl identity init --generate --operator "$OP"
  AGENT=$(ctl identity show --json | jq -r .pubkey)
  same "agent key file is private" "$(ls -l "$XDG_CONFIG_HOME/nostr-agent/agent.nsec" | cut -c1-10)" "-rw-------"
  NOSTR_SECRET_KEY=$OPKEY ctl reply --mode nip17 --to "$AGENT" --relay "$A" --message ping >/dev/null 2>&1
  newkey stray.key; IFS= read -r STRAY < stray.key
  same "a stray key does not consume the saved identity's DMs" "$(NOSTR_SECRET_KEY=$STRAY ctl watch --once --backfill --kinds dms --relay "$A" 2>/dev/null)" ""
  same "a first watch without --backfill hides a waiting DM" "$(ctl watch --once --kinds dms --relay "$A" --state-file "$PWD/other.json" 2>/dev/null)" ""
  same "a slow callback is killed at the adapter's limit" "$(ctl watch --once --backfill --kinds dms --relay "$A" --state-file "$PWD/slow.json" --on-event "python3 $(dirname "$CTL")/on_event_conversation.py --harness cmd --timeout 1 -- sleep 5" 2>&1 | grep -c 'timed out after 1s')" 1
  same "watch receives the operator's DM" "$(ctl watch --once --backfill --kinds dms --relay "$A" 2>/dev/null | jq -r .content)" ping
  same "watch skips a DM it has seen" "$(ctl watch --once --kinds dms --relay "$A" 2>/dev/null)" ""
  for i in 1 2 3 4 5 6 7 8 9 10 11 12; do NOSTR_SECRET_KEY=$OPKEY nak event -k 1 -c "note $i" -p "$AGENT" "$A" < /dev/null >/dev/null 2>&1; done
  same "a poll without a rate limit gets every waiting mention" "$(ctl watch --once --backfill --rate-limit 0 --kinds notes --relay "$A" 2>/dev/null | grep -c '^{')" 12
  ctl watch --once --backfill --ack-on-success --on-event false --kinds notes --relay "$A" --state-file "$PWD/ack.json" >/dev/null 2>&1
  same "failed messages over the rate limit stay unseen" "$(ctl watch --once --backfill --rate-limit 0 --kinds notes --relay "$A" --state-file "$PWD/ack.json" 2>/dev/null | grep -c '^{')" 12
  same "the reply hint names the key file" "$(ctl watch --once --backfill --kinds dms --nsec-file "$XDG_CONFIG_HOME/nostr-agent/agent.nsec" --relay "$A" --state-file "$PWD/hint.json" 2>/dev/null | jq -r .reply_hint.nsec_file)" "$XDG_CONFIG_HOME/nostr-agent/agent.nsec"
  printf '%s' "it's \`pong\`" > reply.txt
  check "reply from a file" python3 -B "$CTL" reply --mode nip17 --to "$OP" --relay "$A" --message - < reply.txt
  same "operator can read the reply" "$(req -k 1059 -p "$OP" "$A" | NOSTR_SECRET_KEY=$OPKEY nak gift unwrap 2>/dev/null | jq -r .content)" "it's \`pong\`"
  echo "not for publishing" > secret.txt
  printf '%s' "@$PWD/secret.txt" > reply.txt
  NOTE=$(req -k 1 -a "$OP" -l 1 "$A" | jq -r .id)
  python3 -B "$CTL" reply --mode note --to "$OP" --reply-to "$NOTE" --root "$AGENT" --relay "$A" --message - < reply.txt >/dev/null 2>&1
  same "a public reply starting with @ is sent as text, with its tags" "$(req -k 1 -a "$AGENT" "$A" | jq -c '[.content, .tags]')" "[\"@$PWD/secret.txt\",[[\"e\",\"$AGENT\",\"\",\"root\"],[\"e\",\"$NOTE\",\"\",\"reply\"],[\"p\",\"$OP\"]]]"
  # The agent's inbox relay asks for a login, and the operator's own list has a broken address
  IFS= read -r AGENTKEY < "$XDG_CONFIG_HOME/nostr-agent/agent.nsec"
  NOSTR_SECRET_KEY=$AGENTKEY nak event -k 10050 -t relay="$INBOX" "$A" < /dev/null >/dev/null 2>&1
  NOSTR_SECRET_KEY=$OPKEY nak event -k 10050 -t "relay=ws://[abc" -t relay=ws://op.example "$A" < /dev/null >/dev/null 2>&1
  NOSTR_SECRET_KEY=$OPKEY ctl reply --mode nip17 --to "$AGENT" --relay "$INBOX" --message locked >/dev/null 2>&1
  same "the inbox relay refuses strangers" "$(req -k 1059 -p "$AGENT" "$INBOX")" ""
  same "a poll logs in to the inbox relay, and replies go to the sender's" "$(ctl watch --once --backfill --kinds dms --relay "$A" --state-file "$PWD/once.json" 2>/dev/null | jq -c '[.content, .reply_hint.relays]')" '["locked",["ws://op.example"]]'
  python3 -B "$CTL" watch --backfill --kinds dms --relay "$A" --state-file "$PWD/live.json" < /dev/null > live.out 2>/dev/null & WATCH=$!
  for _ in 1 2 3 4 5 6 7 8 9 10; do [ -s live.out ] && break; sleep 1; done
  kill "$WATCH"; wait "$WATCH" 2>/dev/null
  refuse "a first watch stops when it cannot read the waiting DMs" ctl watch --once --kinds dms --relay "$A" --dm-relay ws://127.0.0.1:1 --state-file "$PWD/first.json"
  # One of two relays starts after watch; the 10 minutes between reconnects are cut to 1 second
  LATE=ws://127.0.0.1:$((BASE_PORT + 7))
  python3 -B -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); import nostrctl; nostrctl.RECONNECT_SECONDS = 1; nostrctl.main()' "$(dirname "$CTL")" \
    watch --kinds notes --relay "$A" --relay "$LATE" --state-file "$PWD/late.json" < /dev/null > late.out 2>/dev/null & WATCH=$!
  sleep 1
  nak serve --hostname 127.0.0.1 --port "$((BASE_PORT + 7))" < /dev/null > relay-late.log 2>&1 & pids+=($!)
  curl -s -o /dev/null --retry 20 --retry-delay 1 --retry-connrefused "http://127.0.0.1:$((BASE_PORT + 7))/"
  NOSTR_SECRET_KEY=$OPKEY nak event -k 1 -c "late relay" -p "$AGENT" "$LATE" < /dev/null >/dev/null 2>&1
  for _ in $(seq 20); do [ -s late.out ] && break; sleep 1; done
  kill "$WATCH"; wait "$WATCH" 2>/dev/null
  same "a live watch finds a relay that was down" "$(jq -r .content late.out)" "late relay"
  # Two DMs that fail on every try: the context never holds the message itself
  NOSTR_SECRET_KEY=$OPKEY ctl reply --mode nip17 --to "$AGENT" --relay "$A" --message second >/dev/null 2>&1
  printf '#!/bin/sh\njq -c "[.content, [.thread_context[].content]]" >> "%s/tries.out"\nexit 1\n' "$PWD" > fail.sh; chmod 700 fail.sh
  python3 -B -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); import nostrctl; nostrctl.RECONNECT_SECONDS = 1; nostrctl.main()' "$(dirname "$CTL")" \
    watch --backfill --ack-on-success --on-event "$PWD/fail.sh" --kinds dms --relay "$A" --dm-relay "$A" --state-file "$PWD/tries.json" < /dev/null >/dev/null 2>&1 & WATCH=$!
  for _ in $(seq 20); do [ "$(grep -c . tries.out 2>/dev/null)" -ge 4 ] 2>/dev/null && break; sleep 1; done
  kill "$WATCH"; wait "$WATCH" 2>/dev/null
  same "a retried DM is not in its own history" "$(tail -n +3 tries.out | head -2 | sort)" "$(printf '%s\n' '["ping",["second"]]' '["second",["ping"]]')"
  refuse "watch does not start when the relay lookup fails" ctl watch --once --kinds dms --relay ws://127.0.0.1:1
  NOSTR_SECRET_KEY=$AGENTKEY nak event --auth -k 10050 -t relay="$A" "$INBOX" < /dev/null >/dev/null 2>&1
  same "the relay lookup logs in too" "$(ctl watch --once --backfill --kinds dms --relay "$INBOX" --state-file "$PWD/lookup.json" 2>/dev/null | jq -r .content | grep -x ping)" ping
  same "a live watch logs in to the inbox relay" "$(jq -r .content live.out)" locked
  exit "$FAILED"
)

ngit_recipes() (
  setup ngit "$((BASE_PORT + 4)) --grasp" "$((BASE_PORT + 5)) --grasp"
  A=ws://127.0.0.1:$((BASE_PORT + 4)) B=ws://127.0.0.1:$((BASE_PORT + 5))
  export NGITTEST=TRUE NGIT_SECRET_STORAGE=file NGIT_GRASP_DEFAULT_SET="$A;$B" NGIT_RELAY_TIMEOUT_SECS=5 NGIT_RELAY_CONNECT_TIMEOUT_SECS=2
  export NGIT_RELAY_DEFAULT_SET=$A NGIT_RELAY_BLASTER_SET=$A NGIT_RELAY_SIGNER_FALLBACK_SET=$A NGIT_RELAY_ANNOUNCEMENT_INDEXER_SET=$A
  git config --global user.name test; git config --global user.email test@example.invalid; git config --global init.defaultBranch main
  newkey owner.key; newkey contrib.key
  OWNER=$(pubkey owner.key); NPUB=$(nak encode npub "$OWNER" < /dev/null)
  own() { ngit --signer rehearsal "$@" < /dev/null; }
  con() { ngit --signer contrib "$@" < /dev/null; }
  push() { git -c nostr.signer="$1" push "${@:2}" < /dev/null; }
  commit() { echo "$1" >> file; git add file; git commit -qm "$1"; }
  hexid() { nak decode "$(jq -r .id)" < /dev/null | jq -r .id; }
  servers_match() { local s; for s in "$A" "$B"; do [ "$(git ls-remote "${s/ws/http}/$NPUB/demo.git" refs/heads/main 2>/dev/null | cut -f1)" = "$(git rev-parse main)" ] || return 1; done; }
  # Counts events on both relays, so 2 means one event that reached both
  count() { { req "$@" "$A"; req "$@" "$B"; } | grep -c '^{'; }

  check "import a key as a named profile" ngit account login --nsec-file owner.key --profile rehearsal --no-activate --offline
  same "the profile is not the default login" "$(ngit account whoami --json --offline < /dev/null 2>/dev/null | jq -c '[.accounts[].active]')" '[false]'
  ngit account login --nsec-file contrib.key --profile contrib --no-activate --offline >/dev/null 2>&1

  mkdir repo && cd repo && git init -q && commit "first"
  check "ngit init on two servers" own init --name demo --description test --grasp-server "$A" --grasp-server "$B"
  commit "second"
  check "git push" push rehearsal -u origin main
  check "both servers have the pushed commit" servers_match

  ISSUE=$(con issue create --subject bug --body details --json 2>/dev/null | hexid)
  same "issue is on both relays" "$(count -k 1621)" 2
  check "issue comment" own issue comment "$ISSUE" --body looking
  check "issue close" own issue close "$ISSUE"
  check "issue reopen" own issue reopen "$ISSUE"
  commit "Fixes #$(echo "$ISSUE" | cut -c1-8)"
  push rehearsal origin main >/dev/null 2>&1
  same "a pushed 'Fixes #id' resolves the issue" "$(count -k 1631 -t e="$ISSUE")" 2

  git clone -q "$(git remote get-url origin)" ../clone 2>/dev/null; cd ../clone || exit 1
  git switch -qc pr/one; commit "proposal"
  check "push a pr/ branch" push contrib -u origin pr/one
  PR=$(req -k 1618 "$A" | jq -r .id)
  cd ../repo || exit 1
  check "PR checkout" own pr checkout "$PR"
  git switch -q main
  check "PR comment" own pr comment "$PR" --body ok
  (cd ../clone && commit "unreviewed" && push contrib origin pr/one) >/dev/null 2>&1
  refuse "merge refuses a PR that changed since checkout" own pr merge "$PR"
  git branch -D "pr/one($(echo "$PR" | cut -c1-8))" >/dev/null 2>&1
  own pr checkout "$PR" >/dev/null 2>&1; git switch -q main
  check "PR merge" own pr merge "$PR"
  same "merge publishes nothing before the push" "$(count -k 1631 -t e="$PR")" 0
  push rehearsal origin main >/dev/null 2>&1
  same "pushing the merge publishes its status" "$(count -k 1631 -t e="$PR")" 2
  check "both servers have the merge" servers_match

  kill "${pids[1]}"; wait "${pids[1]}" 2>/dev/null
  commit "one server down"
  check "git push exits 0 with a server down" push rehearsal origin main
  refuse "the per-server check notices" servers_match
  exit "$FAILED"
)

nak_recipes > "$work/nak.log" 2>&1 & a=$!
nostrctl_recipes > "$work/ctl.log" 2>&1 & b=$!
ngit_recipes > "$work/ngit.log" 2>&1 & c=$!
status=0
for job in $a $b $c; do wait "$job" || status=1; done
for group in nak ctl ngit; do echo "== $group"; cat "$work/$group.log"; done
if [ "$status" = 0 ]; then echo "all recipes passed"; else echo "some recipes FAILED"; fi
exit "$status"
