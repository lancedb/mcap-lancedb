#!/bin/sh

set -eu

miagent_die() {
  printf '%s\n' "$*" >&2
  exit 1
}

miagent_repo_root() {
  common_dir=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)
  [ -n "${common_dir:-}" ] || miagent_die "miagent-task: not a git repository"

  case "$common_dir" in
    */.git)
      printf '%s\n' "${common_dir%/.git}"
      ;;
    *)
      git rev-parse --show-toplevel 2>/dev/null || miagent_die "miagent-task: not a git repository"
      ;;
  esac
}

miagent_now_utc() {
  date -u +%Y-%m-%dT%H:%M:%SZ
}

miagent_today_utc() {
  date -u +%Y-%m-%d
}

miagent_seed_manifest_path() {
  root=$1
  printf '%s/.miagent/seed-manifest.tsv\n' "$root"
}

miagent_repo_seed_version() {
  root=$1
  awk '/^seed_version:/ { print $2; exit }' "$root/.miagent.yaml" 2>/dev/null || true
}

miagent_seed_manifest_version_for_relpath() {
  root=$1
  relpath=$2
  manifest=$(miagent_seed_manifest_path "$root")
  if [ -f "$manifest" ]; then
    awk -F '\t' -v relpath="$relpath" 'NR > 1 && $1 == relpath { print $2; exit }' "$manifest"
  fi
}

miagent_generator_version() {
  root=$1
  version=$(miagent_seed_manifest_version_for_relpath "$root" ".miagent/scripts/miagent-task" || true)
  if [ -n "${version:-}" ]; then
    printf '%s\n' "$version"
    return 0
  fi
  miagent_repo_seed_version "$root"
}

miagent_seed_manifest_upsert() {
  root=$1
  relpath=$2
  version=$3
  manifest=$(miagent_seed_manifest_path "$root")
  if [ ! -f "$manifest" ]; then
    mkdir -p "$(dirname "$manifest")"
    printf 'path\tmiagent-version\n' >"$manifest"
  fi
  tmp=$(mktemp)
  awk -F '\t' -v relpath="$relpath" -v version="$version" '
    BEGIN {
      updated = 0
      OFS = "\t"
    }
    NR == 1 {
      print
      next
    }
    $1 == relpath {
      if (!updated) {
        print relpath, version
        updated = 1
      }
      next
    }
    {
      print
    }
    END {
      if (!updated) {
        print relpath, version
      }
    }
  ' "$manifest" >"$tmp"
  mv "$tmp" "$manifest"
}

miagent_task_dir() {
  root=$1
  printf '%s/.miagent/tasks\n' "$root"
}

miagent_worktree_base() {
  root=$1
  printf '%s/.miagent-worktrees\n' "$root"
}

miagent_backend_env_path() {
  root=$1
  printf '%s/.miagent/backend.env\n' "$root"
}

miagent_repo_relpath() {
  root=$1
  path=$2
  case "$path" in
    "$root"/*)
      printf '%s\n' "${path#"$root"/}"
      ;;
    *)
      printf '%s\n' "$path"
      ;;
  esac
}

miagent_repo_tier() {
  root=$1
  tier=$(awk '/^tier:/ { print $2; exit }' "$root/.miagent.yaml" 2>/dev/null || true)
  [ -n "${tier:-}" ] || miagent_die "miagent-task: could not read tier from $root/.miagent.yaml"
  printf '%s\n' "$tier"
}

miagent_require_tier_at_least() {
  root=$1
  minimum=$2
  tier=$(miagent_repo_tier "$root")
  [ "$tier" -ge "$minimum" ] || miagent_die "miagent-task: this command requires a Tier $minimum+ repo"
}

miagent_decisions_dir() {
  root=$1
  printf '%s/.miagent/decisions\n' "$root"
}

miagent_worklog_path() {
  root=$1
  printf '%s/.miagent/worklog/activity-log.tsv\n' "$root"
}

miagent_each_worktree_path() {
  git worktree list --porcelain | awk '
    /^worktree / {
      sub(/^worktree /, "", $0)
      print
    }
  '
}

miagent_worktree_for_branch() {
  root=$1
  branch=$2
  git -C "$root" worktree list --porcelain | awk -v branch="$branch" '
    /^worktree / { current = substr($0, 10) }
    /^branch refs\/heads\// {
      if (substr($0, 19) == branch) {
        print current
        exit
      }
    }
  '
}

miagent_resolve_worktree_path() {
  root=$1
  file=$2
  recorded=$(miagent_metadata_value "$file" "Worktree" || true)
  branch=$(miagent_metadata_value "$file" "Branch" || true)
  slug=$(miagent_metadata_value "$file" "Slug" || true)

  case "${recorded:-}" in
    "")
      ;;
    "root repo bootstrap exception before initial commit")
      printf '%s\n' "$root"
      return 0
      ;;
    /*)
      if [ -d "$recorded" ]; then
        printf '%s\n' "$recorded"
        return 0
      fi
      ;;
    *)
      candidate=$root/$recorded
      if [ -d "$candidate" ]; then
        printf '%s\n' "$candidate"
        return 0
      fi
      ;;
  esac

  if [ -n "${branch:-}" ]; then
    candidate=$(miagent_worktree_for_branch "$root" "$branch" || true)
    if [ -n "${candidate:-}" ] && [ -d "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  fi

  if [ -n "${slug:-}" ]; then
    candidate=$(miagent_worktree_base "$root")/$slug
    if [ -d "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  fi

  case "${recorded:-}" in
    "")
      return 0
      ;;
    /*)
      printf '%s\n' "$recorded"
      ;;
    *)
      printf '%s\n' "$root/$recorded"
      ;;
  esac
}

miagent_branch_name() {
  slug=$1
  printf 'miagent/%s\n' "$slug"
}

miagent_shell_quote() {
  value=$1
  escaped=$(printf '%s' "$value" | sed "s/'/'\\\\''/g")
  printf "'%s'\n" "$escaped"
}

miagent_default_agent() {
  printf 'codex\n'
}

miagent_default_backend() {
  printf 'OpenAI\n'
}

miagent_default_role() {
  printf 'developer\n'
}

miagent_default_awaiting() {
  printf '\n'
}

miagent_resolve_role() {
  role=$1
  if [ -n "${role:-}" ]; then
    printf '%s\n' "$role"
  else
    miagent_default_role
  fi
}

miagent_resolve_awaiting() {
  awaiting=$1
  if [ -n "${awaiting:-}" ]; then
    printf '%s\n' "$awaiting"
  else
    miagent_default_awaiting
  fi
}

miagent_display_awaiting() {
  awaiting=$1
  if [ -n "${awaiting:-}" ]; then
    printf '%s\n' "$awaiting"
  else
    printf 'within-task\n'
  fi
}

miagent_coordination_token_valid() {
  value=$1
  printf '%s\n' "$value" | grep -Eq '^[a-z0-9][a-z0-9-]*$'
}

miagent_sync_backend_env_from_record() {
  root=$1
  record=$2
  worktree=$(miagent_resolve_worktree_path "$root" "$record" || true)
  [ -n "${worktree:-}" ] || return 0

  env_path=$(miagent_backend_env_path "$worktree")
  agent=$(miagent_metadata_value "$record" "Agent" || true)
  backend=$(miagent_metadata_value "$record" "Backend" || true)
  model=$(miagent_metadata_value "$record" "Model" || true)
  role=$(miagent_metadata_value "$record" "Role" || true)
  awaiting=$(miagent_metadata_value "$record" "Awaiting" || true)
  slug=$(miagent_metadata_value "$record" "Slug" || true)
  branch=$(miagent_metadata_value "$record" "Branch" || true)
  record_rel=$(miagent_repo_relpath "$worktree" "$record")

  mkdir -p "$(dirname "$env_path")"
  {
    printf '# Generated by miagent-task start\n'
    printf 'MIAGENT_AGENT=%s\n' "$(miagent_shell_quote "${agent:-$(miagent_default_agent)}")"
    printf 'MIAGENT_BACKEND=%s\n' "$(miagent_shell_quote "${backend:-$(miagent_default_backend)}")"
    if [ -n "${model:-}" ]; then
      printf 'MIAGENT_MODEL=%s\n' "$(miagent_shell_quote "$model")"
    fi
    printf 'MIAGENT_ROLE=%s\n' "$(miagent_shell_quote "$(miagent_resolve_role "$role")")"
    printf 'MIAGENT_AWAITING=%s\n' "$(miagent_shell_quote "$(miagent_resolve_awaiting "$awaiting")")"
    printf 'MIAGENT_TASK_SLUG=%s\n' "$(miagent_shell_quote "$slug")"
    printf 'MIAGENT_TASK_BRANCH=%s\n' "$(miagent_shell_quote "$branch")"
    printf 'MIAGENT_TASK_RECORD=%s\n' "$(miagent_shell_quote "$record_rel")"
    printf 'MIAGENT_TASK_WORKTREE=%s\n' "$(miagent_shell_quote "$worktree")"
  } >"$env_path"
}

miagent_actor_backend_model() {
  agent=$1
  backend=$2
  model=$3

  [ -n "${agent:-}" ] || agent=unknown
  [ -n "${backend:-}" ] || backend=unknown

  if [ -n "${model:-}" ]; then
    printf '%s / %s / %s\n' "$agent" "$backend" "$model"
  else
    printf '%s / %s\n' "$agent" "$backend"
  fi
}

miagent_role_awaiting() {
  role=$1
  awaiting=$2

  printf '%s / %s\n' \
    "$(miagent_resolve_role "$role")" \
    "$(miagent_display_awaiting "$awaiting")"
}

miagent_final_disposition_kind() {
  file=$1
  miagent_section_body "$file" "Final Disposition" | miagent_trim_stream | awk '
    NR == 1 {
      line = tolower($0)
      sub(/[[:space:]].*$/, "", line)
      sub(/;.*/, "", line)
      print line
      exit
    }
  '
}

miagent_integration_base_ref() {
  root=$1

  if git -C "$root" show-ref --verify --quiet refs/heads/main; then
    printf '%s\n' "main"
    return 0
  fi
  if git -C "$root" show-ref --verify --quiet refs/remotes/origin/main; then
    printf '%s\n' "origin/main"
    return 0
  fi
  printf '%s\n' "main"
}

miagent_branch_is_merged_into_ref() {
  root=$1
  branch=$2
  ref=$3

  git -C "$root" rev-parse --verify "$branch" >/dev/null 2>&1 || return 1
  git -C "$root" rev-parse --verify "$ref" >/dev/null 2>&1 || return 1
  git -C "$root" merge-base --is-ancestor "$branch" "$ref" 2>/dev/null
}

miagent_slugify() {
  description=$1
  slug=$(
    printf '%s' "$description" |
      LC_ALL=C tr '[:upper:]' '[:lower:]' |
      LC_ALL=C tr -cd '[:alnum:][:space:]-_' |
      sed 's/[^a-z0-9][^a-z0-9]*/-/g; s/^-//; s/-$//'
  )
  slug=$(printf '%s' "$slug" | cut -c1-48)
  if [ -z "$slug" ]; then
    slug=task
  fi
  printf '%s\n' "$slug"
}

miagent_find_unique_slug() {
  root=$1
  description=$2
  base=$(miagent_slugify "$description")
  candidate=$base
  index=2
  while :; do
    branch=$(miagent_branch_name "$candidate")
    worktree=$(miagent_worktree_base "$root")/$candidate
    record=$(miagent_find_task_record "$root" "$candidate" || true)
    if ! git show-ref --verify --quiet "refs/heads/$branch" 2>/dev/null &&
      ! git show-ref --verify --quiet "refs/remotes/$branch" 2>/dev/null &&
      [ ! -e "$worktree" ] &&
      [ -z "$record" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
    suffix="-$index"
    trimmed=$(printf '%s' "$base" | cut -c1-$((48 - ${#suffix})))
    candidate=${trimmed}${suffix}
    index=$((index + 1))
  done
}

miagent_metadata_value() {
  file=$1
  key=$2
  awk -v key="$key" '
    /^## / { exit }
    $0 ~ "^- " key ":" {
      sub("^- " key ":[[:space:]]*", "", $0)
      print
      exit
    }
  ' "$file"
}

miagent_section_body() {
  file=$1
  section=$2
  awk -v section="$section" '
    $0 == "## " section {
      in_section = 1
      next
    }
    /^## / && in_section {
      exit
    }
    in_section {
      print
    }
  ' "$file"
}

miagent_trim_stream() {
  awk '
    { lines[NR] = $0 }
    END {
      first = 0
      for (i = 1; i <= NR; i++) {
        if (lines[i] ~ /[^[:space:]]/) {
          first = i
          break
        }
      }
      if (!first) {
        exit
      }
      last = 0
      for (i = NR; i >= 1; i--) {
        if (lines[i] ~ /[^[:space:]]/) {
          last = i
          break
        }
      }
      for (i = first; i <= last; i++) {
        print lines[i]
      }
    }
  '
}

miagent_first_nonblank_line() {
  awk '
    /[^[:space:]]/ {
      print
      exit
    }
  '
}

miagent_template_marker() {
  printf '%s\n' 'MIAGENT TEMPLATE:'
}

miagent_section_has_template_marker() {
  marker=$(miagent_template_marker)
  awk -v marker="$marker" '
    BEGIN { found = 0 }
    /[^[:space:]]/ {
      found = (index($0, marker) == 1)
      exit
    }
    END { exit(found ? 0 : 1) }
  '
}

miagent_legacy_placeholder_for_section() {
  section=$1
  case "$section" in
    "Intent") printf '%s\n' '<what this task is supposed to accomplish>' ;;
    "Inputs Consulted") printf '%s\n' '<files, docs, external sources read before/during work>' ;;
    "Skills") printf '%s\n' '<list any matching skills under Available; record skills you followed under Used; omit this section if no skills matched>' ;;
    "Work Performed") printf '%s\n' '<commands run, edits made, key outputs>' ;;
    "Files Changed") printf '%s\n' '<path: reason>' ;;
    "Decisions Made") printf '%s\n' '<in-task choices; durable ones get a linked decision record>' ;;
    "Open Questions / Risks") printf '%s\n' '<unresolved items>' ;;
    "Final Disposition") printf '%s\n' '<merged | abandoned | handed-off | other; one line>' ;;
    "Related Records") printf '%s\n' '<links to decision records, reviews, PRs>' ;;
    *) printf '%s\n' '' ;;
  esac
}

miagent_placeholder_for_section() {
  section=$1
  case "$section" in
    "Intent") cat <<'EOF'
MIAGENT TEMPLATE: Required. Replace this block with 1-3 sentences describing what this task is trying to accomplish.
Example: Verify that miagent works end to end in a fresh repo.
EOF
    ;;
    "Dependencies") cat <<'EOF'
MIAGENT TEMPLATE: Optional. List task dependencies one per line.
Use `- <slug>` for same-repo tasks, `- <repo-path>#<slug>` for cross-repo tasks, or `none` when there are no dependencies.
EOF
    ;;
    "Inputs Consulted") cat <<'EOF'
MIAGENT TEMPLATE: Optional. List files, docs, commands, or external sources consulted during the task.
Use `none` if nothing was consulted and you want to make that explicit.
EOF
    ;;
    "Skills") cat <<'EOF'
MIAGENT TEMPLATE: Optional. List any matching skills under `Available:` and record skills you followed under `Used:`.
Omit this section if no skill matched the task.
EOF
    ;;
    "Work Performed") cat <<'EOF'
MIAGENT TEMPLATE: Required. Summarize the work that actually happened.
Include commands run, edits made, and notable outputs in plain language.
EOF
    ;;
    "Files Changed") cat <<'EOF'
MIAGENT TEMPLATE: Required. List one file per line as `<path>: <reason>`.
Use `no files changed` when that is true.
EOF
    ;;
    "Decisions Made") cat <<'EOF'
MIAGENT TEMPLATE: Optional. Capture in-task choices here.
If a choice should outlive the task, also run `.miagent/scripts/miagent-task decide "<title>"` in Tier 2+ repos.
EOF
    ;;
    "Verification") cat <<'EOF'
MIAGENT TEMPLATE: Required. Replace this block with verification evidence.
The first non-blank line must be exactly `Status: <not-run|partial|passed|failed|n/a>`.
If you use `Status: not-run`, the next non-blank line must be `Reason: <text>`.
Example:
Status: passed
Ran `bats tests/doctor.bats`
EOF
    ;;
    "Open Questions / Risks") cat <<'EOF'
MIAGENT TEMPLATE: Optional. List unresolved questions, risks, or follow-up concerns.
Use `none` if there are no open questions and you want to make that explicit.
EOF
    ;;
    "Final Disposition") cat <<'EOF'
MIAGENT TEMPLATE: Required. End with one line describing the closeout state.
Use one of: `merged`, `abandoned`, `handed-off`, or `other; <brief explanation>`.
EOF
    ;;
    "Related Records") cat <<'EOF'
MIAGENT TEMPLATE: Optional. Link decision records, reviews, PRs, or other durable artifacts here.
Use one relative path per line when applicable.
EOF
    ;;
    *) printf '%s\n' '' ;;
  esac
}

miagent_record_status() {
  file=$1
  miagent_metadata_value "$file" "Status" || true
}

miagent_has_section() {
  file=$1
  section=$2
  awk -v section="$section" '
    $0 == "## " section {
      found = 1
      exit
    }
    END {
      exit found ? 0 : 1
    }
  ' "$file"
}

miagent_section_is_empty() {
  file=$1
  section=$2
  body=$(miagent_section_body "$file" "$section" | miagent_trim_stream)
  if [ -z "${body:-}" ]; then
    return 0
  fi
  if printf '%s\n' "$body" | miagent_section_has_template_marker; then
    return 0
  fi
  legacy=$(miagent_legacy_placeholder_for_section "$section")
  if [ -n "${legacy:-}" ] && [ "$body" = "$legacy" ]; then
    return 0
  fi
  return 1
}

miagent_replace_section_body() {
  file=$1
  section=$2
  body=$3
  body_file=$(mktemp)
  tmp=$(mktemp)
  printf '%s\n' "$body" >"$body_file"
  awk -v section="$section" -v body_file="$body_file" '
    BEGIN {
      while ((getline line < body_file) > 0) {
        replacement = replacement line "\n"
      }
      close(body_file)
    }
    $0 == "## " section {
      print
      printf "%s", replacement
      in_section = 1
      next
    }
    /^## / && in_section {
      in_section = 0
    }
    in_section { next }
    { print }
  ' "$file" >"$tmp"
  mv "$tmp" "$file"
  rm -f "$body_file"
}

miagent_append_section_line() {
  file=$1
  section=$2
  line=$3
  body=$(miagent_section_body "$file" "$section" | miagent_trim_stream)
  placeholder=$(miagent_placeholder_for_section "$section")

  if printf '%s\n' "$body" | grep -Fxq "$line"; then
    return 0
  fi

  if [ -z "${body:-}" ] || printf '%s\n' "$body" | miagent_section_has_template_marker; then
    replacement=$line
  else
    replacement=$(printf '%s\n%s\n' "$body" "$line")
  fi
  miagent_replace_section_body "$file" "$section" "$replacement"
}

miagent_verification_status() {
  file=$1
  first_line=$(miagent_section_body "$file" "Verification" | miagent_first_nonblank_line || true)
  case "$first_line" in
    "Status: "*) printf '%s\n' "${first_line#Status: }" ;;
    *) printf '%s\n' invalid ;;
  esac
}

miagent_verification_issue() {
  file=$1
  body=$(miagent_section_body "$file" "Verification")
  first_line=$(printf '%s\n' "$body" | miagent_first_nonblank_line || true)
  case "$first_line" in
    "Status: not-run")
      second_line=$(printf '%s\n' "$body" | awk '
        /[^[:space:]]/ {
          count += 1
          if (count == 2) {
            print
            exit
          }
        }
      ' || true)
      case "$second_line" in
        "Reason: "*) return 0 ;;
        *) printf '%s\n' "Verification requires 'Reason: <text>' after 'Status: not-run'"; return 1 ;;
      esac
      ;;
    "Status: partial" | "Status: passed" | "Status: failed" | "Status: n/a")
      return 0
      ;;
    *)
      printf '%s\n' "Verification must start with 'Status: <value>'"
      return 1
      ;;
  esac
}

miagent_duplicate_section_issue() {
  file=$1
  awk '
    /^## / {
      headers[$0] += 1
      if (headers[$0] > 1) {
        sub(/^## /, "", $0)
        printf "duplicate section '\''%s'\''\n", $0
        exit 1
      }
    }
  ' "$file"
}

miagent_metadata_consistency_issue() {
  file=$1
  status=$(miagent_record_status "$file")
  finished=$(miagent_metadata_value "$file" "Finished" || true)
  final_disposition=$(miagent_section_body "$file" "Final Disposition" | miagent_trim_stream)

  case "$status" in
    active|planned)
      if [ -n "${finished:-}" ]; then
        printf "%s\n" "status '$status' conflicts with populated Finished timestamp"
        return 1
      fi
      case "${final_disposition:-}" in
        ""|"<merged | abandoned | handed-off | other; one line>"|"in progress")
          ;;
        *)
          printf "%s\n" "status '$status' conflicts with final disposition '$final_disposition'"
          return 1
          ;;
      esac
      ;;
    finished|abandoned)
      if [ -z "${finished:-}" ]; then
        printf "%s\n" "status '$status' requires a Finished timestamp"
        return 1
      fi
      ;;
  esac
}

miagent_integrity_issue() {
  file=$1
  issue=$(miagent_duplicate_section_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  issue=$(miagent_metadata_consistency_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  issue=$(miagent_dependency_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  miagent_verification_issue "$file"
}

miagent_finish_record_consistency_issue() {
  file=$1
  status=$(miagent_record_status "$file")
  finished=$(miagent_metadata_value "$file" "Finished" || true)

  case "$status" in
    active|planned)
      if [ -n "${finished:-}" ]; then
        printf "%s\n" "status '$status' conflicts with populated Finished timestamp"
        return 1
      fi
      ;;
    finished|abandoned)
      if [ -z "${finished:-}" ]; then
        printf "%s\n" "status '$status' requires a Finished timestamp"
        return 1
      fi
      ;;
  esac
}

miagent_dependency_refs() {
  file=$1
  body=$(miagent_section_body "$file" "Dependencies" | miagent_trim_stream)
  case "${body:-}" in
    "" | "none" | "no dependencies" | "<none>")
      return 0
      ;;
  esac

  printf '%s\n' "$body" | awk '
    /^[[:space:]]*$/ { next }
    /^[[:space:]]*-[[:space:]]+/ {
      ref = $0
      sub(/^[[:space:]]*-[[:space:]]+/, "", ref)
      sub(/[[:space:]]+$/, "", ref)
      if (ref != "") {
        print ref
      }
    }
  '
}

miagent_dependency_issue() {
  file=$1
  body=$(miagent_section_body "$file" "Dependencies" | miagent_trim_stream)
  case "${body:-}" in
    "" | "none" | "no dependencies" | "<none>")
      return 0
      ;;
  esac

  printf '%s\n' "$body" | awk '
    /^[[:space:]]*$/ { next }
    /^[[:space:]]*-[[:space:]]+/ {
      ref = $0
      sub(/^[[:space:]]*-[[:space:]]+/, "", ref)
      sub(/[[:space:]]+$/, "", ref)
      if (ref == "") {
        print "Dependencies contains an empty entry"
        exit 1
      }
      hash = index(ref, "#")
      if (hash > 0) {
        repo = substr(ref, 1, hash - 1)
        slug = substr(ref, hash + 1)
        if (repo == "" || slug == "") {
          print "Dependencies entries must use - <slug> or - <repo-path>#<slug>"
          exit 1
        }
      } else {
        slug = ref
      }
      if (slug !~ /^[a-z0-9][a-z0-9-]*$/) {
        printf "Dependencies entry '%s' has an invalid slug\n", ref
        exit 1
      }
      next
    }
    {
      print "Dependencies entries must use - <slug> or - <repo-path>#<slug>"
      exit 1
    }
  '
}

miagent_parse_dependency_ref() {
  ref=$1
  case "$ref" in
    *'#'*)
      MIAGENT_DEP_KIND=cross-repo
      MIAGENT_DEP_REPO_PATH=${ref%#*}
      MIAGENT_DEP_SLUG=${ref##*#}
      ;;
    *)
      MIAGENT_DEP_KIND=local
      MIAGENT_DEP_REPO_PATH=
      MIAGENT_DEP_SLUG=$ref
      ;;
  esac
}

miagent_unresolved_dependencies() {
  root=$1
  file=$2
  current_slug=$(miagent_metadata_value "$file" "Slug" || true)

  issue=$(miagent_dependency_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi

  miagent_dependency_refs "$file" | while IFS= read -r ref; do
    miagent_parse_dependency_ref "$ref"
    case "$MIAGENT_DEP_KIND" in
      local)
        if [ -n "${current_slug:-}" ] && [ "$MIAGENT_DEP_SLUG" = "$current_slug" ]; then
          printf '%s\tdepends on itself\n' "$ref"
          continue
        fi
        dep_record=$(miagent_find_task_record_across_worktrees "$root" "$MIAGENT_DEP_SLUG" || true)
        if [ -z "${dep_record:-}" ]; then
          printf '%s\tno task record found\n' "$ref"
          continue
        fi
        dep_status=$(miagent_metadata_value "$dep_record" "Status" || true)
        dep_finished=$(miagent_metadata_value "$dep_record" "Finished" || true)
        if [ "$dep_status" != "finished" ] || [ -z "${dep_finished:-}" ]; then
          [ -n "${dep_status:-}" ] || dep_status=unknown
          printf '%s\tstatus=%s\n' "$ref" "$dep_status"
        fi
        ;;
      cross-repo)
        printf '%s\tcross-repo dependencies are not yet supported\n' "$ref"
        ;;
    esac
  done
}

miagent_finish_record_issue() {
  file=$1
  issue=$(miagent_duplicate_section_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  issue=$(miagent_finish_record_consistency_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  for section in "Intent" "Work Performed" "Files Changed" "Verification" "Final Disposition"; do
    if miagent_section_is_empty "$file" "$section"; then
      printf '%s\n' "missing required section '$section'"
      return 1
    fi
  done
  for section in "Dependencies" "Inputs Consulted" "Decisions Made" "Open Questions / Risks" "Related Records"; do
    if miagent_has_section "$file" "$section" && miagent_section_is_empty "$file" "$section"; then
      printf '%s\n' "section '$section' still contains the template placeholder"
      return 1
    fi
  done
  issue=$(miagent_dependency_issue "$file" || true)
  if [ -n "${issue:-}" ]; then
    printf '%s\n' "$issue"
    return 1
  fi
  miagent_verification_issue "$file"
}

miagent_active_record_issue() {
  file=$1
  miagent_integrity_issue "$file"
}

miagent_record_issue() {
  file=$1
  status=$(miagent_record_status "$file")
  case "$status" in
    active)
      miagent_active_record_issue "$file"
      ;;
    *)
      miagent_finish_record_issue "$file"
      ;;
  esac
}

miagent_validate_required_sections() {
  file=$1
  issue=$(miagent_finish_record_issue "$file" || true)
  if [ -n "$issue" ]; then
    miagent_die "miagent-task: $issue"
  fi
}

miagent_find_task_record() {
  root=$1
  slug=$2
  task_dir=$(miagent_task_dir "$root")
  find "$task_dir" -type f -name "*-$slug.md" | sort | head -n 1
}

miagent_find_task_record_across_worktrees() {
  root=$1
  slug=$2

  record=$(miagent_find_task_record "$root" "$slug" || true)
  if [ -n "$record" ]; then
    printf '%s\n' "$record"
    return 0
  fi

  miagent_each_worktree_path | while IFS= read -r worktree; do
    [ "$worktree" = "$root" ] && continue
    task_dir=$(miagent_task_dir "$worktree")
    [ -d "$task_dir" ] || continue
    candidate=$(find "$task_dir" -type f -name "*-$slug.md" | sort | head -n 1)
    if [ -n "$candidate" ]; then
      printf '%s\n' "$candidate"
      exit 0
    fi
  done
}

miagent_file_mtime_epoch() {
  file=$1
  stat -f %m "$file" 2>/dev/null || stat -c %Y "$file"
}

miagent_format_epoch_utc() {
  epoch=$1
  date -u -r "$epoch" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "@$epoch" +%Y-%m-%dT%H:%M:%SZ
}

miagent_update_metadata_field() {
  file=$1
  key=$2
  value=$3
  tmp=$(mktemp)
  awk -v key="$key" -v value="$value" '
    BEGIN { updated = 0 }
    /^## / && !updated {
      print "- " key ": " value
      updated = 1
    }
    $0 ~ "^- " key ":" {
      print "- " key ": " value
      updated = 1
      next
    }
    {
      print
    }
    END {
      if (!updated) {
        print "- " key ": " value
      }
    }
  ' "$file" >"$tmp"
  mv "$tmp" "$file"
}

miagent_task_record_relpath() {
  root=$1
  file=$2
  case "$file" in
    */.miagent/tasks/*)
      printf '.miagent/tasks/%s\n' "${file##*/.miagent/tasks/}"
      return 0
      ;;
  esac
  miagent_repo_relpath "$root" "$file"
}

miagent_decision_count_for_record() {
  file=$1
  miagent_section_body "$file" "Related Records" | awk '
    /decisions\/[0-9][0-9][0-9][0-9]-.*\.md/ { count += 1; next }
    /decisions\/[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z-.*\.md/ { count += 1 }
    END { print count + 0 }
  '
}

miagent_next_decision_prefix() {
  date -u +%Y%m%dT%H%M%SZ
}

miagent_files_changed_count() {
  file=$1
  body=$(miagent_section_body "$file" "Files Changed" | miagent_trim_stream)
  case "$body" in
    "" | "<path: reason>" | "no files changed")
      printf '0\n'
      ;;
    *)
      printf '%s\n' "$body" | miagent_count_nonblank_lines
      ;;
  esac
}

miagent_worklog_header() {
  printf 'date\tslug\tstatus\tactor\tbackend\tfiles-changed-count\tverification\tdecision-count\tseed-version\ttask-record\n'
}

miagent_tsv_field() {
  printf '%s' "$1" | tr '\t\r\n' '   '
}

miagent_ensure_worklog_file() {
  root=$1
  path=$(miagent_worklog_path "$root")
  if [ ! -f "$path" ]; then
    mkdir -p "$(dirname "$path")"
    miagent_worklog_header >"$path"
    return 0
  fi

  current_header=$(sed -n '1p' "$path")
  old_header=$(printf 'date\tslug\tstatus\tactor\tbackend\tfiles-changed-count\tverification\tdecision-count\ttask-record')
  new_header=$(printf 'date\tslug\tstatus\tactor\tbackend\tfiles-changed-count\tverification\tdecision-count\tseed-version\ttask-record')
  if [ "$current_header" = "$old_header" ]; then
    tmp=$(mktemp)
    {
      printf '%s\n' "$new_header"
      tail -n +2 "$path"
    } >"$tmp"
    mv "$tmp" "$path"
  fi
}

miagent_upsert_worklog_row() {
  root=$1
  file=$2
  path=$(miagent_worklog_path "$root")
  relpath=$(miagent_task_record_relpath "$root" "$file")
  slug=$(miagent_metadata_value "$file" "Slug" || true)
  status=$(miagent_metadata_value "$file" "Status" || true)
  actor=$(miagent_metadata_value "$file" "Agent" || true)
  backend=$(miagent_metadata_value "$file" "Backend" || true)
  finished=$(miagent_metadata_value "$file" "Finished" || true)
  verification=$(miagent_verification_status "$file")
  decision_count=$(miagent_decision_count_for_record "$file")
  files_changed_count=$(miagent_files_changed_count "$file")
  generator_version=$(miagent_generator_version "$root")
  date=${finished%%T*}
  if [ -z "${date:-}" ]; then
    date=$(miagent_today_utc)
  fi

  miagent_ensure_worklog_file "$root"

  tmp=$(mktemp)
  awk -F '\t' -v task_record="$relpath" '
    NR == 1 || $NF != task_record { print }
  ' "$path" >"$tmp"
  mv "$tmp" "$path"

  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
    "$(miagent_tsv_field "$date")" \
    "$(miagent_tsv_field "$slug")" \
    "$(miagent_tsv_field "$status")" \
    "$(miagent_tsv_field "$actor")" \
    "$(miagent_tsv_field "$backend")" \
    "$(miagent_tsv_field "$files_changed_count")" \
    "$(miagent_tsv_field "$verification")" \
    "$(miagent_tsv_field "$decision_count")" \
    "$(miagent_tsv_field "$generator_version")" \
    "$(miagent_tsv_field "$relpath")" >>"$path"
}

miagent_current_branch() {
  git branch --show-current 2>/dev/null || true
}

miagent_current_task_record() {
  root=$1
  current_pwd=${2:-$(pwd)}
  branch=$(miagent_current_branch)
  case "$branch" in
    miagent/*)
      slug=${branch#miagent/}
      record=$(miagent_find_task_record_across_worktrees "$root" "$slug" || true)
      if [ -n "$record" ]; then
        printf '%s\n' "$record"
        return 0
      fi
      ;;
  esac

  task_dir=$(miagent_task_dir "$root")
  find "$task_dir" -type f -name '*.md' ! -name 'README.md' | while IFS= read -r file; do
    worktree=$(miagent_resolve_worktree_path "$root" "$file" || true)
    status=$(miagent_metadata_value "$file" "Status" || true)
    if [ "$worktree" = "$current_pwd" ] && [ "$status" = "active" ]; then
      printf '%s\n' "$file"
      exit 0
    fi
  done
}

miagent_open_in_editor() {
  path=$1
  if [ "${MIAGENT_NO_OPEN_EDITOR:-0}" = "1" ]; then
    return 0
  fi
  if command -v zed >/dev/null 2>&1; then
    zed "$path" >/dev/null 2>&1 &
  fi
}

miagent_count_nonblank_lines() {
  awk '
    /[^[:space:]]/ { count += 1 }
    END { print count + 0 }
  '
}
