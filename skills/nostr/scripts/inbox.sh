#!/usr/bin/env bash
# Prints unseen kind-1 mentions and NIP-17 DMs for the saved identity as JSON lines, oldest first.
# Only the operator's and allowlisted senders' text is shown. See references/identity.md.
set -u
umask 077

usage="Usage: inbox.sh [--days N] [--relay URL]... [--timeout N]
  --days N     how far back to look (default 14)
  --relay URL  relay for mentions and for the kind-10050 inbox lookup (repeatable)
  --timeout N  seconds to wait for one relay or remote signer request (default 60)
Exit codes: 0 complete, 1 a relay or signer failed so messages may be missing, 2 setup problem"

incomplete=0
fail() { echo "[inbox: $1]" >&2; exit 2; }
warn() { echo "[inbox: $1]" >&2; incomplete=1; }
# nak puts the full bunker:// address, secret included, in its errors
last_error() { sed 's#bunker://[^[:space:]]*#bunker://<redacted>#g' "$tmp/err" | grep -v "^$\|failed to connect to any" | tail -n 1; }

days=14 relays=() timeout=60
while [ $# -gt 0 ]; do
  case $1 in
    --days) [[ ${2:-} =~ ^[0-9]{1,4}$ ]] || fail "--days needs a number"; days=$2; shift 2 ;;
    --relay) [[ ${2:-} =~ ^wss?:// ]] || fail "--relay needs a ws:// or wss:// URL"; relays+=("$2"); shift 2 ;;
    --timeout) [[ ${2:-} =~ ^[1-9][0-9]{0,3}$ ]] || fail "--timeout needs a number of seconds"; timeout=$2; shift 2 ;;
    -h|--help) echo "$usage"; exit 0 ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
done
[ ${#relays[@]} -gt 0 ] || relays=(wss://relay.primal.net wss://relay.snort.social)

for tool in nak jq; do command -v "$tool" > /dev/null || fail "missing tool: $tool"; done
read -r tmp < <(mktemp -d "${TMPDIR:-/tmp}/nostr-inbox.XXXXXX") && [ -d "$tmp" ] || fail "cannot create a temporary folder"
child=
trap '[ -z "$child" ] || kill -9 "$child" 2> /dev/null; rm -rf "$tmp"' EXIT
trap 'exit 130' INT TERM

# limited <command>: stops it after $timeout seconds with status 137, because nak waits forever for a dead remote signer.
# Never run it in a pipe: the EXIT trap could not stop the child then
limited() {
  local start=$SECONDS status
  "$@" <&0 &
  child=$!
  while kill -0 "$child" 2> /dev/null; do
    if (( SECONDS - start >= timeout )); then kill -9 "$child" 2> /dev/null; break; fi
    sleep 0.1
  done
  wait "$child" 2> /dev/null
  status=$?
  child=
  return "$status"
}

# ---- identity ----

identity="${XDG_CONFIG_HOME:-$HOME/.config}/nostr-agent/identity.json"
[ -r "$identity" ] || fail "cannot read $identity; set up an identity first, or allow access to it if this is a sandbox"
jq -e 'type == "object"' "$identity" > /dev/null 2>&1 || fail "$identity is not valid JSON"

IFS= read -r key_file < <(jq -r '.secret_file // .nsec_file // empty' "$identity") || fail "$identity names no secret_file"
[ -r "$key_file" ] || fail "cannot read the key file $key_file"
read -r mode < <(ls -lL "$key_file" | cut -c5-10)
[ "$mode" = "------" ] || fail "other users can access $key_file; run: chmod 600 on it"
# The saved key only: with no key, nak would use the machine's default key
export NOSTR_SECRET_KEY=
read -r NOSTR_SECRET_KEY < "$key_file"
[ -n "$NOSTR_SECRET_KEY" ] || fail "the first line of $key_file is empty"

me=
read -r me < <(jq -r '.pubkey // empty | ascii_downcase' "$identity")
if [ -z "$me" ]; then
  read -r npub < <(jq -r '.npub // empty' "$identity") || fail "$identity has no pubkey"
  read -r me < <(nak decode "$npub" < /dev/null 2> /dev/null)
fi
[[ $me =~ ^[0-9a-f]{64}$ ]] || fail "$identity has no valid pubkey"
bunker=0
if [[ $NOSTR_SECRET_KEY == bunker://* ]]; then
  bunker=1
else
  read -r derived < <(nak key public < "$key_file" 2> /dev/null)
  [ "${derived:-}" = "$me" ] || fail "the key in $key_file does not belong to the pubkey in $identity"
fi

jq -c --arg me "$me" '
  ([.allowlist[]? | {(ascii_downcase): "allowlist"}] + [.operator // empty | {(ascii_downcase): "operator"}])
  | add // {} | del(.[$me])' "$identity" > "$tmp/trust.json" 2> /dev/null || fail "$identity has a broken operator or allowlist"
jq -e 'all(keys[]; test("^[0-9a-f]{64}$"))' "$tmp/trust.json" > /dev/null || fail "operator and allowlist must be 64-character hex pubkeys"
authors=()
while read -r pubkey; do authors+=(-a "$pubkey"); done < <(jq -r 'keys[]' "$tmp/trust.json")
[ ${#authors[@]} -gt 0 ] || fail "$identity names no operator or allowlist, so nobody may reach the agent"

# ---- history ----

history="${XDG_STATE_HOME:-$HOME/.local/state}/nostr-agent/inbox-history.jsonl"
mkdir -p "${history%/*}" && : >> "$history" || fail "cannot write $history"
# A sender who was ignored as a stranger and trusted later is shown after all
jq -nRc --slurpfile trust "$tmp/trust.json" '
  reduce (inputs | fromjson? | objects | select(.id | type == "string")) as $e ({};
    if $e.status == "ignored" and $trust[0][$e.from // ""] then . else .[$e.id] = true end)' "$history" > "$tmp/seen.json" || fail "cannot read $history"

# ---- fetch ----

# fetch <relay> <nak req flags>: prints events, and warns when the relay did not serve them all.
# With --force-pre-auth, returns 4 when there is no login challenge and 5 when the relay refuses the login.
# shortcut: nak v0.23.0 hides a connection that drops halfway, so detect it here once nak reports it
fetch() {
  local relay=$1 start=$SECONDS status reason
  shift
  limited nak req --auth "$@" "$relay" < /dev/null > "$tmp/got" 2> "$tmp/err"
  status=$?
  grep -q "no challenge, can't AUTH" "$tmp/err" && return 4
  if [ "$status" = 3 ] && grep -q 'authenticating as' "$tmp/err"; then warn "$relay refused the login, so messages may be missing"; return 5; fi
  if [ "$status" != 0 ] || grep -q 'CLOSED:\|auth failed' "$tmp/err"; then
    read -r reason < <(last_error)
    warn "$relay failed: ${reason:-exit $status}"
  elif (( SECONDS - start >= 7 )); then
    # nak stops waiting after 7 seconds and still exits 0
    warn "$relay was too slow, so messages may be missing"
  fi
  grep '^{' "$tmp/got" > "$tmp/events" || return 0
  # nak req does not check the ID, so a relay could repeat a handled message under a new one
  if nak verify < "$tmp/events" > /dev/null 2>&1; then cat "$tmp/events"; else warn "$relay sent invalid events, so all of its answer was dropped"; fi
}

# fetch_wraps <relay>: some relays leave out DMs before a login instead of asking for one, so log in first
fetch_wraps() {
  local relay=$1 before=$until next status same_date pages=0 misses=0 crowded=0 login=--force-pre-auth
  for _ in {1..25}; do
    fetch "$relay" "$login" --paginate -k 1059 -p "$me" -s "$dm_since" -u "$before" > "$tmp/page"
    status=$?
    # nak waits only a moment for the challenge, so a slow relay gets three tries
    if [ "$status" = 4 ] && (( ++misses < 3 )); then continue; fi
    if [ "$status" != 0 ]; then login=--force-pre-auth=false; continue; fi
    [ -s "$tmp/page" ] || break
    cat "$tmp/page"
    # A relay that has more events of one second than fit on a page hides the rest, and nak stops paging there.
    # Then this loop finds older events, or many share a date
    (( ++pages < 2 )) || crowded=1
    read -r next same_date < <(jq -rs '"\((map(.created_at) | min) - 1) \(group_by(.created_at) | map(length) | max)"' "$tmp/page")
    [ "$same_date" -lt 100 ] || crowded=1
    [ "$next" -lt "$before" ] || break
    before=$next
  done
  [ "$crowded" = 0 ] || warn "$relay has many messages with the same date, which can hide others"
}

# --paginate leaves out events dated in the future unless -u allows them, and senders' clocks can be fast
read -r since dm_since until < <(jq -nr --arg days "$days" '(now | floor) as $now | ($now - ($days | tonumber) * 86400) as $since | "\($since) \($since - 172800) \($now + 900)"')
: > "$tmp/lists"; : > "$tmp/notes"; : > "$tmp/wraps"
for relay in "${relays[@]}"; do
  fetch "$relay" -k 10050 -a "$me" >> "$tmp/lists"
  fetch "$relay" --paginate -k 1 -p "$me" "${authors[@]}" -s "$since" -u "$until" >> "$tmp/notes"
done
inbox=()
while IFS= read -r relay; do inbox+=("$relay"); done < <(jq -rs --arg me "$me" '
  map(select(.kind == 10050 and .pubkey == $me)) | max_by(.created_at) // empty
  | [.tags[] | select(.[0] == "relay") | .[1] | strings | select(test("^wss?://[^\\s]+$"))] | unique[]' "$tmp/lists")
[ ${#inbox[@]} -gt 0 ] || inbox=("${relays[@]}")
# Senders may date a gift wrap up to two days back (NIP-59)
for relay in "${inbox[@]}"; do fetch_wraps "$relay" >> "$tmp/wraps"; done

# ---- sort out ----

: > "$tmp/out"
jq -c --arg me "$me" --slurpfile seen "$tmp/seen.json" --slurpfile trust "$tmp/trust.json" '
  select(.kind == 1 and $trust[0][.pubkey] and ($seen[0][.id] | not) and any(.tags[]; .[0] == "p" and .[1] == $me))
  | {id, kind, from: .pubkey, trust: $trust[0][.pubkey], sent: .created_at, content, tags}' "$tmp/notes" >> "$tmp/out"

# show <from> <trust> <problem>: prints a wrap without any text from its sender
show() {
  jq -c --arg from "$1" --arg trust "$2" --arg problem "$3" \
    '{id, kind, from: (if $from == "" then null else $from end), trust: $trust, sent: .created_at, problem: $problem}' "$tmp/wrap" >> "$tmp/out"
}
# Saved at once, so that a check which is stopped early makes progress
ignore() {
  jq -c --arg from "$1" '{id, kind, from: (if $from == "" then null else $from end), sent: .created_at,
    handled_at: (now | floor), status: "ignored", reply_id: null}' "$tmp/wrap" >> "$history" || warn "cannot write $history"
}
# open <peer> <file>: decrypts the content of the event in <file>
open() {
  jq -j .content "$2" > "$tmp/cipher"
  if [ "$bunker" = 1 ]; then limited nak decrypt -p "$1" < "$tmp/cipher" 2> "$tmp/err"
  else nak decrypt -p "$1" < "$tmp/cipher" 2> "$tmp/err"; fi
}
# Did the remote signer try to decrypt? If not, the wrap may be good, so it stays unseen.
# A signer that rejects the agent also gives a `response error:`, but as `failed to connect to bunker`
answered() { [ "$bunker" = 0 ] || grep -q 'failed to decrypt: response error:' "$tmp/err"; }
# signer_failed <status> <event id>
signer_failed() {
  local reason
  read -r reason < <(last_error)
  [ "$1" != 137 ] || reason="no answer in $timeout seconds"
  warn "remote signer failed on $2: ${reason:-unknown error}"
}
# A live signer can stay silent on one message, for example when its answer is too large for the relay
signer_alive() {
  echo junk > "$tmp/cipher"
  limited nak decrypt -p "$me" < "$tmp/cipher" > /dev/null 2> "$tmp/err"
  answered
}

jq -cs --slurpfile seen "$tmp/seen.json" 'unique_by(.id)[] | select(.kind == 1059 and ($seen[0][.id] | not))' "$tmp/wraps" > "$tmp/todo"
while IFS= read -r line <&3; do
  printf '%s\n' "$line" > "$tmp/wrap"
  read -r id peer < <(jq -r '"\(.id) \(.pubkey)"' "$tmp/wrap")
  # `nak gift unwrap` would ask public relays about the agent and the sender
  open "$peer" "$tmp/wrap" > "$tmp/seal"; status=$?
  if [ "$status" != 0 ]; then
    if ! answered; then
      signer_failed "$status" "$id"
      [ "$status" = 137 ] || continue
      signer_alive || break
      show "" unreadable "the remote signer gave no answer"; continue
    fi
    show "" unreadable "cannot be decrypted"
    # A signer can also refuse a good wrap, so the agent decides about that one
    [ "$bunker" = 1 ] || ignore ""
    continue
  fi
  # The seal's signature is the only proof of who sent the message. The sender wrote this text, so
  # rewrite it as one plain object: nak then verifies exactly what jq reads below
  if ! jq -ces 'if length == 1 and .[0].kind == 13 then .[0] else empty end' "$tmp/seal" > "$tmp/seal.json" 2> /dev/null \
    || ! nak verify < "$tmp/seal.json" > /dev/null 2>&1; then
    show "" unreadable "has no valid seal"; ignore ""; continue
  fi
  read -r from < <(jq -r .pubkey "$tmp/seal.json")
  read -r trust < <(jq -r --arg from "$from" '.[$from] // "stranger"' "$tmp/trust.json")
  if [ "$from" = "$me" ]; then ignore "$from"; continue; fi
  if [ "$trust" = stranger ]; then show "$from" stranger "not on the allowlist"; ignore "$from"; continue; fi
  open "$from" "$tmp/seal.json" > "$tmp/rumor"; status=$?
  if [ "$status" != 0 ] && ! answered; then
    signer_failed "$status" "$id"
    [ "$status" = 137 ] || continue
    signer_alive || break
    show "$from" "$trust" "the remote signer gave no answer"; continue
  fi
  if [ "$status" != 0 ] || ! jq -es 'length == 1 and (.[0].content | type == "string")' "$tmp/rumor" > /dev/null 2>&1; then
    show "$from" "$trust" "cannot be decrypted; the sender may use a separate encryption key (NIP-4E)"; continue
  fi
  jq -c --arg from "$from" --arg trust "$trust" --slurpfile wrap "$tmp/wrap" '
    {id: $wrap[0].id, kind: 1059, from: $from, trust: $trust, sent: (.created_at // $wrap[0].created_at),
     rumor_kind: .kind, content, tags: (.tags // [])}' "$tmp/rumor" >> "$tmp/out"
done 3< "$tmp/todo"

jq -cs 'unique_by(.id) | sort_by(.sent)[]' "$tmp/out" || exit 1
exit "$incomplete"
