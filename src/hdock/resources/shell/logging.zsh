# Command log in JSON Lines. How it works: docs/architecture.md, section 7.

zmodload zsh/datetime
zmodload zsh/system

typeset -g _hdock_log_file=/workspace/logs/history/commands.jsonl
typeset -g _hdock_command_id=""
typeset -gi _hdock_counter=0

if [[ -z "$HDOCK_SESSION" ]]; then
  strftime -s HDOCK_SESSION '%Y%m%dT%H%M%S' $EPOCHSECONDS
  HDOCK_SESSION+="-$(od -An -N2 -tx1 /dev/urandom | tr -d ' \n')"
fi
# Not exported: a zsh opened inside this one would repeat the identifiers.
typeset -g +x HDOCK_SESSION

# Leaves in REPLY the time with the zone as +01:00 (zsh can only write +0100).
_hdock_timestamp() {
  emulate -L zsh
  local ts
  strftime -s ts '%Y-%m-%dT%H:%M:%S%z' $EPOCHSECONDS
  REPLY="${ts[1,-3]}:${ts[-2,-1]}"
}

# Adds a line to the log. The arguments are those of jq.
_hdock_write() {
  emulate -L zsh
  local line
  line="$(command jq -nc "$@" 2>/dev/null)" || return 1
  # A single write per line: two terminals at once do not get mixed up.
  { syswrite -- "$line"$'\n' >>| "$_hdock_log_file" } 2>/dev/null
}

_hdock_warn() {
  emulate -L zsh
  print -P -u2 '%B%F{red}LOG NOT AVAILABLE%f%b: this command is not fully logged.'
}

_hdock_preexec() {
  emulate -L zsh
  local REPLY
  _hdock_timestamp
  (( _hdock_counter += 1 ))
  _hdock_command_id="${HDOCK_SESSION}-${_hdock_counter}"
  if ! _hdock_write \
      --arg id "$_hdock_command_id" --arg ts "$REPLY" --arg cwd "$PWD" --arg cmd "$1" \
      '{event: "start", id: $id, ts: $ts, cwd: $cwd, cmd: $cmd}'; then
    # Without a "start", the "end" is not written either.
    _hdock_command_id=""
    _hdock_warn
  fi
}

_hdock_precmd() {
  local -i exit_code=$?
  emulate -L zsh
  # Empty if Enter was pressed without typing anything.
  if [[ -z "$_hdock_command_id" ]]; then
    return 0
  fi
  local REPLY
  _hdock_timestamp
  if ! _hdock_write \
      --arg id "$_hdock_command_id" --arg ts "$REPLY" --argjson exit_code "$exit_code" \
      '{event: "end", id: $id, ts: $ts, exit_code: $exit_code}'; then
    _hdock_warn
  fi
  _hdock_command_id=""
}

# First in line: this way they read the exit code before another plugin changes it.
typeset -ga preexec_functions precmd_functions
preexec_functions=(_hdock_preexec $preexec_functions)
precmd_functions=(_hdock_precmd $precmd_functions)
