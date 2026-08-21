# Load KEY=VALUE files into the environment without overriding variables that
# are already set (including empty values). Safe to source from start scripts.
# Requires REPO_ROOT.

_load_one_env_file() {
  local file="$1"
  local line key val
  [[ -f "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[[:space:]]*$ ]] && continue
    if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
      key="${BASH_REMATCH[1]}"
      val="${BASH_REMATCH[2]}"
      case "$val" in
        \"*\") val="${val:1:${#val}-2}" ;;
        \'*\') val="${val:1:${#val}-2}" ;;
      esac
      if [[ ! -v "$key" ]]; then
        export "${key}=${val}"
      fi
    fi
  done < "$file"
}

_load_one_env_file "${REPO_ROOT}/.env"
_load_one_env_file "${REPO_ROOT}/vendor/tqqq-sqqq-alerts/.env"
unset -f _load_one_env_file
