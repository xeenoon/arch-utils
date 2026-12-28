# Sourced by build.sh. Only the caller handles backups and service reloads.
install_background_limits() {
  local units="$1" pool="$2" high="$3" maximum="$4"
  local legacy="$units/app.slice.d/10-cpu-reserve.conf"
  local target="$units/background.slice.d/10-cpu-reserve.conf"
  local templates="$REPO_DIR/config/systemd"
  local temporary
  temporary="$(mktemp -d)"

  # Compare complete rendered bytes, including the original comments. If hardware
  # or budget changed, leave the old file for review instead of guessing ownership.
  local -a substitutions=(
    -e "s/__POOL_CPUS__/${pool}/g"
    -e "s/__APP_MEM_HIGH__/${high}M/g"
    -e "s/__APP_MEM_MAX__/${maximum}M/g"
  )
  sed "${substitutions[@]}" "$templates/legacy-app-slice.conf.in" > "$temporary/old"
  sed "${substitutions[@]}" "$templates/user/background.slice.d/10-cpu-reserve.conf" > "$temporary/new"

  if [[ -L "$units" || -L "${target%/*}" || -L "$target" || -e "$target" ]]; then
    if [[ -L "$units" || -L "${target%/*}" || -L "$target" || ! -f "$target" ]] ||
       ! cmp -s "$temporary/new" "$target"; then
      echo "    preserving custom background limits: $target" >&2
    fi
  else
    install -Dm644 "$temporary/new" "$target"
  fi

  if [[ -L "$legacy" || -e "$legacy" ]]; then
    if [[ ! -L "$units" && ! -L "${legacy%/*}" && ! -L "$legacy" && -f "$legacy" ]] &&
       cmp -s "$temporary/old" "$legacy"; then
      backup_target "$legacy"
      rm -- "$legacy"
      echo "    backed up and retired the old app.slice limit"
    else
      echo "    preserving unrecognized app.slice limits, review: $legacy" >&2
    fi
  fi
  rm -r -- "$temporary"
}
