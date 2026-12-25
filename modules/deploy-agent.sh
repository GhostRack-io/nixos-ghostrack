# Wrapped with the locked NixOS packages by deploy.nix.
umask 077
profile=/nix/var/nix/profiles/system
current_system=/run/current-system
registration=/run/ghostrack/identity
journal=$STATE_DIRECTORY/journal.json
old_gcroot=/nix/var/nix/gcroots/ghostrack-deployment-previous
new_gcroot=/nix/var/nix/gcroots/ghostrack-deployment-candidate
api=$GHOSTRACK_APP_ORIGIN/v1/nix/guest/deployments
authority_token='' epoch='' account='' journal_epoch='' journal_registration='' token_registration='' renew=0 issued=0
active='' rolled_to='' cache_host='' failed_unit='' failed_check='' room_detail=''
# Free space a copy leaves the running system when older generations can
# give it.
spare=$((256 * 1024 * 1024))
# Seconds past the settle window for units that still change state then.
# systemd gives a oneshot no start timeout, so this bound is the agent's own.
systemd_grace=120
# The executable this process runs, and whether its last turn settled a job.
own_executable=$0 settled=false

store_path() {
  [[ $1 =~ ^/nix/store/[0123456789abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9._+?=-]+$ && ${#1} -le 255 ]]
}

uuid() {
  [[ $1 =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]]
}

https() {
  curl --disable --silent --fail --proto '=https' --proto-redir '=https' --max-redirs 0 \
    --connect-timeout 5 --max-time 25 --max-filesize 24576 --noproxy '*' "$@"
}

exchange() {
  local endpoint=$1
  jq -Rsc '{secret: sub("\n$"; ""), app: "nix"}' "$registration" |
    https --header 'Content-Type: application/json' --data-binary @- \
      "$GHOSTRACK_CORE_ORIGIN/v1/instance-identity/$endpoint" |
    jq -er '.token | select(test("^[A-Za-z0-9_.-]{1,1024}$"))'
}

refresh() {
  local now payload claims registration_before
  now=$(date +%s)
  if (( now < renew )) && [[ -n $authority_token ]]; then return 0; fi
  [[ -r $registration && $(stat -c '%u:%a:%s' "$registration") =~ ^0:(400|600):(64|65)$ ]] || return 1
  registration_before=$(registration_digest) || return 1
  authority_token=$(exchange authority-token) || return 1
  token_registration=$(registration_digest) || return 1
  [[ $token_registration == "$registration_before" ]] || return 1
  payload=${authority_token%%.*}
  payload=${payload//-/+}
  payload=${payload//_/\/}
  case $((${#payload} % 4)) in
    2) payload+="==" ;;
    3) payload+="=" ;;
  esac
  # The epoch discards a stale local journal and the account bounds the
  # offered cache. The app verifies the signature against current core
  # state on every operation.
  claims=$(printf '%s' "$payload" | base64 --decode 2>/dev/null) || return 1
  epoch=$(jq -er '.authority_epoch' <<<"$claims") && uuid "$epoch" || return 1
  account=$(jq -er '.account_id' <<<"$claims") && uuid "$account" || return 1
  issued=$now renew=$((now + 720))
}

post() {
  local action=$1 code
  code=$(https --config <(printf 'header = "Authorization: Bearer %s"\n' "$authority_token") \
    --header 'Content-Type: application/json' --data-binary "@$RUNTIME_DIRECTORY/request" \
    --output "$RUNTIME_DIRECTORY/reply" --write-out '%{http_code}' "$api/$action") || {
      if [[ $code == 401 ]]; then renew=0; fi
      return 1
    }
  [[ $code == 200 || $code == 204 ]]
}

write_journal() {
  jq -cn --arg job "$job" --arg attempt "$attempt" --arg authority_epoch "$journal_epoch" \
    --arg old "$old" --arg new "$new" --arg phase "$1" --arg registration "$journal_registration" \
    --arg active "$active" \
    '{job:$job, attempt:$attempt, epoch:$authority_epoch, old:$old, new:$new, phase:$phase, registration:$registration, active:$active}' \
    >"$journal.next" && sync "$journal.next" && mv -Tf "$journal.next" "$journal" && sync "${journal%/*}"
}

clear_roots() {
  local root
  for root in "$old_gcroot" "$new_gcroot"; do
    if [[ -L $root ]]; then unlink "$root" || return 1; fi
  done
}

clear_journal() {
  unlink "$journal" && sync "${journal%/*}" || return 1
  clear_roots
}

registration_digest() {
  local digest
  digest=$(sha256sum <"$registration") || return 1
  printf '%s' "${digest%% *}"
}

load_journal() {
  local prior_epoch live_registration
  prior_epoch=$(jq -er '.epoch' "$journal") || return 1
  if [[ -n $epoch && $prior_epoch != "$epoch" ]]; then clear_journal; return 1; fi
  journal_epoch=$prior_epoch
  journal_registration=$(jq -er '.registration // ""' "$journal") || return 1
  if [[ -n $journal_registration ]]; then
    live_registration=$(registration_digest) || return 1
    if [[ $journal_registration != "$live_registration" ]]; then clear_journal; return 1; fi
  fi
  job=$(jq -er '.job' "$journal") && uuid "$job" &&
    attempt=$(jq -er '.attempt' "$journal") && uuid "$attempt" &&
    old=$(jq -er '.old' "$journal") && store_path "$old" &&
    new=$(jq -er '.new' "$journal") && store_path "$new" &&
    active=$(jq -er '.active // ""' "$journal") &&
    phase=$(jq -er '.phase' "$journal") || return 1
  if [[ $phase == drifted ]]; then store_path "$active" || return 1; fi
}

run_switch() {
  local root=$1 action=$2
  [[ -x $root/bin/switch-to-configuration ]] || return 1
  timeout --kill-after=10s 180s "$root/bin/switch-to-configuration" "$action" >/dev/null 2>&1
}

boot_profile() {
  if [[ -L /sbin/init ]]; then
    [[ $(readlink -e /sbin/init) == "$(readlink -e "$1/init")" ]]
  else
    grep -Fq -- "$1/init" /sbin/init
  fi
}

converged() {
  [[ $(readlink -e "$profile") == "$1" && $(readlink -e "$current_system") == "$1" ]] && boot_profile "$1"
}

# Leave the system profile as it is, drop the job's roots and report the
# profile that is really there. The candidate is never left uncommitted.
leave() {
  local permanent
  permanent=$(readlink -e "$profile") && store_path "$permanent" || return 2
  [[ $permanent != "$new" ]] || return 1
  active=$permanent
  clear_roots && write_journal drifted || return 2
}

# The system profile is neither side of the job, for example after a manual
# `nixos-rebuild switch`: leave it. The profile decides. A running system
# switched by hand under either side's profile is rolled back like any
# other, so an uncommitted candidate never stays the boot profile.
drift() {
  local permanent
  permanent=$(readlink -e "$profile") || return 2
  if [[ $permanent == "$old" || $permanent == "$new" ]]; then return 1; fi
  leave
}

rollback() {
  local live_registration
  if [[ -n $journal_registration ]]; then
    live_registration=$(registration_digest) || return 1
    if [[ $journal_registration != "$live_registration" ]]; then clear_journal; renew=0; return 1; fi
  fi
  local drifted=0
  drift || drifted=$?
  case $drifted in
    0) rolled_to=$active; return 0 ;;
    1) ;;
    *) return 1 ;;
  esac
  rolled_to=$old
  # A copy interrupted by a restart can leave the disk full: free it and
  # write again.
  write_journal rolling_back || { collect_garbage; write_journal rolling_back; } || return 1
  if [[ $(readlink -e "$profile") != "$old" ]]; then
    timeout --kill-after=5s 30s nix-env --profile "$profile" --set "$old" >/dev/null 2>&1 || return 1
  fi
  run_switch "$old" switch && converged "$old" && write_journal rolled_back
}

# Keep the newest five system generations. nix-env never deletes the current
# one; the previous system is among the five, and the app's pins are gcroots.
prune_generations() {
  timeout --kill-after=5s 60s nix-env --profile "$profile" --delete-generations +5 >/dev/null 2>&1
}

# Delete the store paths no root holds. Every kept generation, the running
# and booted systems and any gcroot stay. A failed or slow collection is
# logged and changes nothing else.
collect_garbage() {
  local status=0
  timeout --kill-after=10s "${GHOSTRACK_DEPLOY_GC_TIMEOUT:-600s}" nix-store --gc >/dev/null 2>&1 || status=$?
  if ((status != 0)); then
    printf 'ghostrack-deploy: nix-store --gc ended with status %d\n' "$status" >&2
  fi
  return 0
}

final_report() {
  local reported=$1 committed=$2 expected=$3
  jq -cn --arg job_id "$job" --arg attempt_id "$attempt" --arg active_profile "$reported" \
    --argjson committed "$committed" '{version:1, $job_id, $attempt_id, $active_profile, $committed}' \
    >"$RUNTIME_DIRECTORY/request" && post final || return 1
  jq -e --arg job "$job" --arg phase "$expected" '.job_id == $job and .phase == $phase and .settled == true' \
    "$RUNTIME_DIRECTORY/reply" >/dev/null || return 1
  clear_journal || return 1
  if [[ $committed == true ]]; then prune_generations || :; fi
  collect_garbage
  settled=true
}

recover_local() {
  load_journal || return 1
  case $phase in
    # A committed candidate stays committed while it is the boot profile.
    committed) [[ $(readlink -e "$profile") == "$new" ]] || leave ;;
    rolled_back) converged "$old" || rollback ;;
    drifted) return 0 ;;
    offered|trial|rolling_back|committing) rollback ;;
    *) return 1 ;;
  esac
}

recover() {
  recover_local && load_journal || return 1
  case $phase in
    committed) final_report "$new" true committed ;;
    rolled_back) final_report "$old" false rolled_back ;;
    drifted) final_report "$active" false rolled_back ;;
    *) return 1 ;;
  esac
}

# Turn `systemctl show` output for several units into one JSON object by unit.
parse_show() {
  jq -Rs 'split("\n\n") | map(select(length > 0) | split("\n") | map(select(contains("=")) | capture("^(?<key>[^=]+)=(?<value>.*)$")) | from_entries) | map({key:.Id,value:.}) | from_entries'
}

systemd_state() {
  local unit
  local -a units=()
  timeout 5s systemctl list-units --all --type=service --plain --no-legend --no-pager >"$RUNTIME_DIRECTORY/units" || return 1
  while read -r unit _; do
    [[ $unit == *.service ]] && units+=("$unit")
  done <"$RUNTIME_DIRECTORY/units"
  ((${#units[@]} > 0 && ${#units[@]} <= 4096)) || return 1
  timeout 5s systemctl show --property=Id,InvocationID,Type,ActiveState,SubState,Result,NRestarts,ActiveEnterTimestampMonotonic,InactiveExitTimestampMonotonic,TriggeredBy -- "${units[@]}" |
    parse_show >"$1"
}

# Print `failed UNIT`, `pending UNIT`, `timer UNIT` or `healthy`, in this
# rank, for the units that changed between two snapshots. A changed unit
# fails on a failed result or state, an automatic restart or a grown restart
# count, waits while it changes state, and is healthy otherwise, whatever its
# type. A waiting unit is `timer` when it is a oneshot that a timer triggers
# and `pending` otherwise. The triggers alone do not make a unit changed: a
# new timer for a unit that failed earlier is no new failure.
classify_units() {
  jq -er --slurpfile before "$1" '
    def restarts: if . == null or . == "" then 0 else tonumber end;
    def timer_job: .Type == "oneshot" and ((.TriggeredBy // "") | split(" ") | any(endswith(".timer")));
    [to_entries[] |
      .key as $key | .value as $after | ($before[0][$key] // {}) as $old |
      if ($old | del(.TriggeredBy)) == ($after | del(.TriggeredBy)) then {state: "healthy"}
      elif ($after.Result // "success") != "success" or $after.ActiveState == "failed" or
           (($after.SubState // "") | startswith("auto-restart")) or
           (($after.NRestarts | restarts) > ($old.NRestarts | restarts))
      then {state: "failed", unit: $key}
      elif $after.ActiveState == "activating" or $after.ActiveState == "reloading" or
           $after.ActiveState == "deactivating"
      then {state: (if $after | timer_job then "timer" else "pending" end), unit: $key}
      else {state: "healthy"} end
    ] | (map(select(.state == "failed")) | first) // (map(select(.state == "pending")) | first) //
        (map(select(.state == "timer")) | first) // {state: "healthy"}
      | if .state == "healthy" then .state else "\(.state) \(.unit)" end
    ' "$2"
}

# Watch the changed units for the settle window. A failure ends it at once.
# At its end a good poll without a waiting unit passes. A waiting unit or a
# failed poll gets the grace, whose end is fixed then and in which the first
# such poll passes: a start that is still pending at its end fails, and a
# timer's job that the grace saw running is the system's schedule, not the
# deployment. A failed poll is skipped, but a window or a grace without a
# good one fails.
check_systemd() {
  local end=$((SECONDS + $1)) grace=false state='' latest
  failed_unit=''
  while :; do
    if systemd_state "$RUNTIME_DIRECTORY/after" &&
      latest=$(classify_units "$RUNTIME_DIRECTORY/before" "$RUNTIME_DIRECTORY/after"); then
      state=$latest
      if [[ $state == failed\ * ]]; then failed_unit=${state#failed }; return 1; fi
      if [[ $grace == true && $state == healthy ]]; then return 0; fi
    else
      latest=''
    fi
    if (( SECONDS >= end )); then
      if [[ $grace == true ]]; then
        if [[ $state == timer\ * ]]; then
          printf 'ghostrack-deploy: %s is still running for its timer and does not fail the deployment\n' \
            "${state#timer }" >&2
          return 0
        fi
        failed_unit=${state#pending }
        return 1
      fi
      [[ $latest != healthy ]] || return 0
      [[ -n $state ]] || return 1
      # The window's last good poll may be old by now. It still names a
      # pending start, but only the grace's own polls can pass the trial.
      [[ $state == pending\ * ]] || state=''
      grace=true end=$((end + systemd_grace))
    fi
    sleep 1
  done
}

check_one() {
  local check=$1 kind port timeout_sec scheme=http path status actual want request
  local -a argv=() insecure=()
  kind=$(jq -er .type <<<"$check") && timeout_sec=$(jq -er .timeout_seconds <<<"$check") || return 1
  if [[ $kind == command ]]; then
    mapfile -t argv < <(jq -er '.argv[]' <<<"$check")
    ((${#argv[@]} > 0)) && timeout --kill-after=1s -- "${timeout_sec}s" "${argv[@]}" >/dev/null 2>&1
    return
  fi
  port=$(jq -er .port <<<"$check") || return 1
  case $kind in
    tcp)
      # The nested shell receives the validated port as its positional argument.
      # shellcheck disable=SC2016
      timeout "${timeout_sec}s" bash -c 'exec 3<>"/dev/tcp/127.0.0.1/$1"' bash "$port" >/dev/null 2>&1 ;;
    udp)
      request=$(jq -er .request_hex <<<"$check") && want=$(jq -er .response_hex <<<"$check") || return 1
      actual=$(printf '%s' "$request" | xxd -r -p |
        timeout "$((timeout_sec + 1))s" socat -t "$timeout_sec" -T "$timeout_sec" - "UDP:127.0.0.1:$port" |
        head -c 257 | xxd -p -c 256) || return 1
      [[ $actual == "${want,,}" ]] ;;
    http)
      path=$(jq -er .path <<<"$check") && status=$(jq -er .status <<<"$check") || return 1
      # The loopback name cannot match a certificate. The inside check proves
      # the service answers over TLS; the outside check proves the certificate.
      if jq -e .tls <<<"$check" >/dev/null; then scheme=https insecure=(--insecure); fi
      actual=$(curl --disable --silent --noproxy '*' --proto '=http,https' --max-redirs 0 \
        --max-time "$timeout_sec" --max-filesize 1048576 --output /dev/null --write-out '%{http_code}' \
        "${insecure[@]}" "$scheme://127.0.0.1:$port$path") || return 1
      [[ $actual == "$status" ]] ;;
    *) return 1 ;;
  esac
}

checks() {
  local offer=$1 entry index
  failed_check=''
  while IFS= read -r entry; do
    index=$(jq -er .index <<<"$entry") || return 1
    if ! check_one "$(jq -c .check <<<"$entry")"; then
      failed_check="$index $(jq -r .check.type <<<"$entry")"
      return 1
    fi
  done < <(jq -c '.health.checks | to_entries[] | select(.value.type | startswith("outside_") | not) | {index: (.key + 1), check: .value}' "$offer")
}

# The offered cache must be an HTTPS account path for the token's own
# account, with no userinfo, query or other path.
cache_target() {
  local url=$1 host owner
  [[ $url =~ ^https://([a-z0-9.-]+)(:[0-9]{1,5})?/accounts/([0-9a-f-]{36})$ ]] || return 1
  host=${BASH_REMATCH[1]} owner=${BASH_REMATCH[3]}
  uuid "$owner" && [[ $owner == "$account" ]] || return 1
  cache_host=$host
}

free_bytes() {
  local avail size
  read -r avail size < <(stat -f -c '%a %S' /nix/store) &&
    [[ $avail =~ ^[0-9]{1,15}$ && $size =~ ^[0-9]{1,6}$ ]] || return 1
  printf '%s\n' "$((avail * size))"
}

# The NAR bytes of the candidate's closure, listed in
# $RUNTIME_DIRECTORY/closure, that the local store lacks.
missing_bytes() {
  local path size total=0
  while read -r path size; do
    store_path "$path" && [[ $size =~ ^[0-9]{1,15}$ ]] || return 1
    [[ -e $path ]] || total=$((total + size))
  done <"$RUNTIME_DIRECTORY/closure"
  printf '%s\n' "$total"
}

# The system generations other than the profile's current one, oldest first.
older_generations() {
  local number _day _time mark
  timeout --kill-after=5s 30s nix-env --profile "$profile" --list-generations \
    >"$RUNTIME_DIRECTORY/generations" 2>/dev/null || return 1
  while read -r number _day _time mark; do
    [[ $number =~ ^[0-9]{1,9}$ ]] || return 1
    [[ $mark == '(current)' ]] || printf '%s\n' "$number"
  done <"$RUNTIME_DIRECTORY/generations"
}

# The NAR bytes of the paths `nix path-info` lists for its arguments.
listed_bytes() {
  local path size total=0
  timeout --kill-after=5s 60s nix path-info --size "$@" >"$RUNTIME_DIRECTORY/sizes" 2>/dev/null || return 1
  while read -r path size; do
    [[ -n $path && $size =~ ^[0-9]{1,15}$ ]] || return 1
    total=$((total + size))
  done <"$RUNTIME_DIRECTORY/sizes"
  printf '%s\n' "$total"
}

# Whether deleting every older generation could free enough: the store's
# paths outside the current and booted systems, with the same allowance.
# Unknown sizes allow it.
deletions_can_fit() {
  local all kept
  all=$(listed_bytes --all) &&
    kept=$(listed_bytes --recursive -- "$profile" "$current_system" /run/booted-system) || return 0
  ((free + (all - kept) + (all - kept) / 4 >= need))
}

# 0 when the store has the copy's room and the spare, 1 when it lacks them,
# 2 when either size is unknown. The copy takes the NAR bytes the store
# lacks and a quarter more for file system blocks and the store database
# (a sixth in the local test).
room() {
  missing=$(missing_bytes) && free=$(free_bytes) || return 2
  need=$((missing + missing / 4))
  ((free >= need + spare)) || return 1
}

# Before the copy, collect garbage and then delete older system generations,
# oldest first, until the copy and the spare fit. The current generation, the
# running and booted systems and the job's roots stay. A copy that does not
# fit even then is not started, and generations are not deleted for a copy
# that could not fit without them. Without the closure's size the copy goes
# ahead.
make_room() {
  local url=$1 status=0 generation missing=0 free=0 need=0
  timeout --kill-after=5s 300s nix path-info --store "$url" --recursive --size \
    --option netrc-file "$RUNTIME_DIRECTORY/netrc" --option narinfo-cache-negative-ttl 0 \
    --option download-attempts 10 \
    -- "$new" >"$RUNTIME_DIRECTORY/closure" 2>/dev/null || status=2
  if ((status == 0)); then room || status=$?; fi
  if ((status == 1)); then
    collect_garbage
    status=0
    room || status=$?
  fi
  if ((status == 1)) && deletions_can_fit && older_generations >"$RUNTIME_DIRECTORY/older"; then
    while ((status == 1)) && read -r generation; do
      timeout --kill-after=5s 60s nix-env --profile "$profile" --delete-generations "$generation" \
        >/dev/null 2>&1 || break
      collect_garbage
      status=0
      room || status=$?
    done <"$RUNTIME_DIRECTORY/older"
  fi
  case $status in
    0) return 0 ;;
    2)
      printf 'ghostrack-deploy: the candidate size is unknown; copying without making room\n' >&2
      return 0
      ;;
  esac
  ((free < need)) || return 0
  room_detail="disk: $((need >> 20)) MiB needed, $((free >> 20)) MiB free"
  return 1
}

# A cache node answers a miss it is still fetching 503 after 5 s and Nix
# tries again: ten attempts give a cold miss about two minutes.
fetch_candidate() {
  local offer=$1 url key_url login key
  url=$(jq -er '.cache.url' "$offer") && key_url=$(jq -er '.cache.public_key_url' "$offer") &&
    login=$(jq -er '.cache.login | select(. == "ghost-cache")' "$offer") || return 1
  cache_target "$url" && [[ $key_url == "$url/ghostrack-cache-key" ]] || return 1
  {
    printf 'machine %s login %s password ' "$cache_host" "$login"
    jq -er '.cache.password | select(test("^[A-Za-z0-9_-]{1,150}$"))' "$offer"
  } >"$RUNTIME_DIRECTORY/netrc" || return 1
  key=$(https --netrc-file "$RUNTIME_DIRECTORY/netrc" "$key_url") || {
    room_detail='the cache key was not fetched'
    return 1
  }
  [[ $key =~ ^ghostrack-[0-9a-f]{32}-1:[A-Za-z0-9+/]{43}=$ ]] || {
    room_detail='the cache key is not valid'
    return 1
  }
  make_room "$url" || return 1
  # Nix's last error line is the failure's detail: it names a path or a
  # URL, never the netrc's password.
  if ! timeout --kill-after=5s 1800s nix copy --from "$url" --to local \
    --option netrc-file "$RUNTIME_DIRECTORY/netrc" --option require-sigs true \
    --option substituters '' --option narinfo-cache-negative-ttl 0 \
    --option download-attempts 10 \
    --option trusted-public-keys "$key $GHOSTRACK_PUBLIC_CACHE_KEYS" -- "$new" \
    >/dev/null 2>"$RUNTIME_DIRECTORY/fetch.err"; then
    room_detail="nix copy: $(grep -v '^[[:space:]]*$' "$RUNTIME_DIRECTORY/fetch.err" | tail -n 1 |
      tr -cd '[:print:]' | cut -c1-200)"
    return 1
  fi
  nix path-info -- "$new" >/dev/null 2>&1 || {
    room_detail='the copied system is not valid'
    return 1
  }
  [[ -x $new/bin/switch-to-configuration && -f $new/etc/systemd/system/ghostrack-deploy.service ]] || {
    room_detail='the copied system is not a GhostRack system'
    return 1
  }
}

tested_report() {
  local healthy=$1 stage=$2 detail=$3
  jq -cn --arg job_id "$job" --arg attempt_id "$attempt" --arg tested_profile "$new" \
    --argjson healthy "$healthy" --arg stage "$stage" --arg detail "${detail:0:256}" '
    {version:1, $job_id, $attempt_id, $tested_profile, $healthy}
    + (if $stage == "" then {} else {failure: {$stage, $detail}} end)' >"$RUNTIME_DIRECTORY/request"
}

trial() {
  local offer=$1 duration healthy=false stage='' detail='' switched=false
  duration=$(jq -er '.health.settle_seconds' "$offer") || return 1
  room_detail=''
  if ! fetch_candidate "$offer"; then
    stage=fetch detail=$room_detail
    # A failed copy can fill the disk with paths no root holds. Free them
    # before the report and the rollback write anything.
    collect_garbage
  elif ln -sfn "$new" "$new_gcroot" && systemd_state "$RUNTIME_DIRECTORY/before" &&
    write_journal trial; then
    # `test` also fails when a unit fails to start: name that unit below.
    if run_switch "$new" test; then switched=true; fi
  else
    stage=activate
  fi
  if [[ -n $stage ]]; then
    :
  elif ! { [[ $(readlink -e "$current_system") == "$new" ]] &&
      [[ $(readlink -e "$profile") == "$old" ]] && boot_profile "$old"; }; then
    stage=activate
  elif ! check_systemd "$duration"; then
    stage=systemd detail=$failed_unit
  elif [[ $switched != true ]]; then
    stage=activate
  elif ! checks "$offer"; then
    stage=check detail=$failed_check
  else
    healthy=true
  fi
  : >"$RUNTIME_DIRECTORY/netrc"
  local trial_epoch=$epoch
  refresh || { rollback; return 1; }
  [[ $trial_epoch == "$epoch" ]] || return 1
  tested_report "$healthy" "$stage" "$detail" || return 1
  if post tested && [[ $healthy == true ]] &&
    jq -e --arg job "$job" '.phase == "commit_granted" and .job_id == $job and .settled == false' \
      "$RUNTIME_DIRECTORY/reply" >/dev/null && write_journal committing &&
    timeout --kill-after=5s 30s nix-env --profile "$profile" --set "$new" >/dev/null 2>&1 &&
    run_switch "$new" switch && converged "$new"; then
    write_journal committed && final_report "$new" true committed
  else
    rollback && final_report "$rolled_to" false rolled_back
  fi
}

pull() {
  local offer=$RUNTIME_DIRECTORY/offer.json current
  current=$(readlink -e "$profile") && store_path "$current" || return 1
  jq -cn --arg active_profile "$current" '{version:1, $active_profile}' >"$RUNTIME_DIRECTORY/request"
  post pull || return 1
  [[ -s $RUNTIME_DIRECTORY/reply ]] || return 0
  # The offer's cache credential ends with the token that took it. Take the
  # offer again under a fresh token, so the fetch has the credential's full
  # 15 minutes.
  if (( $(date +%s) - issued > 60 )); then
    renew=0
    refresh && post pull || return 1
    [[ -s $RUNTIME_DIRECTORY/reply ]] || return 0
  fi
  mv -Tf "$RUNTIME_DIRECTORY/reply" "$offer"
  job=$(jq -er '.job_id' "$offer") && uuid "$job" &&
    attempt=$(jq -er '.attempt_id' "$offer") && uuid "$attempt" &&
    old=$(jq -er '.old_profile' "$offer") && store_path "$old" &&
    new=$(jq -er '.root_path' "$offer") && store_path "$new" &&
    phase=$(jq -er '.phase' "$offer") || return 1
  journal_epoch=$epoch
  journal_registration=$(registration_digest) || return 1
  [[ $journal_registration == "$token_registration" ]] || { renew=0; return 1; }
  active=''
  if [[ $old != "$current" ]]; then
    # The job was offered for a profile this guest no longer runs. Only the
    # app's own records can settle a candidate that is already running.
    [[ $current != "$new" ]] || return 1
    active=$current
    write_journal drifted || return 1
  else
    ln -sfn "$old" "$old_gcroot" && write_journal offered || return 1
  fi
  if [[ $phase == offered && -z $active ]]; then trial "$offer"; else recover; fi
  local result=$?
  : >"$offer"
  return "$result"
}

# Whether systemd now has another executable for this service than the one
# this process runs. Unknown paths count as the same one.
agent_replaced() {
  local start installed own
  start=$(timeout 5s systemctl show --property=ExecStart --value ghostrack-deploy.service) || return 1
  [[ $start =~ ^\{\ path=([^\ ]+)\ \; ]] || return 1
  installed=$(readlink -e "${BASH_REMATCH[1]}") && own=$(readlink -e "$own_executable") || return 1
  [[ $installed != "$own" ]]
}

main() {
  exec 9>"$STATE_DIRECTORY/lock"
  flock -n 9 || exit 1
  # A crash during a trial must restore the booted profile even during a
  # core outage. Permanent reports still require live authority.
  local backoff=1
  while :; do
    settled=false
    if { [[ ! -f $journal ]] || recover_local; } &&
      refresh && { if [[ -f $journal ]]; then recover; else pull; fi; }; then
      backoff=1
      # A switch never restarts this service, so a settled job may have
      # installed another agent. systemd starts it once this one ends.
      if [[ $settled == true ]] && agent_replaced; then
        printf 'ghostrack-deploy: restarting into the installed agent\n' >&2
        exit 0
      fi
      sleep 15
    else
      sleep "$backoff"
      if (( backoff < 32 )); then backoff=$((backoff * 2)); fi
    fi
  done
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main; fi
