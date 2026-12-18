import os
import sys
import textwrap

from agtbox import core, releases

_SCRIPT = r'''set -euo pipefail
mkdir -p "${AGT_PREFIX}/bin" "$(dirname "${AGT_STAMP}")"
WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT

@CONSTS@

# Print a tool's version (modes documented on releases.Release).
resolve() {  # api  where_key  field
  [ -z "$1" ] && return 0
  if [ -z "$3" ]; then
    local url tag
    url=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$1") || return 1
    tag=${url##*/}
    case $tag in v[0-9]*|[0-9]*) printf '%s\n' "$tag" ;; *) return 1 ;; esac
    return 0
  fi
  curl -fsSL "$1" | WHERE="$2" FIELD="$3" python3 -c '
import json, os, sys
rows = json.load(sys.stdin)
rows = rows if isinstance(rows, list) else [rows]
w = os.environ["WHERE"]
print(next(r for r in rows if not w or r.get(w))[os.environ["FIELD"]])' 2>/dev/null
}

_subst() {  # template  version
  local s=$1 v=$2
  s=${s//@VER@/$v}
  s=${s//@VERNOV@/${v#v}}
  printf '%s' "$s"
}

_download() {  # url  dest  [extra tar args...]
  local url=$1 dest=$2; shift 2
  local taropt
  case $url in
    *.tar.xz) taropt=-xJ ;;
    *)        taropt=-xz ;;
  esac
  mkdir -p "$dest"
  curl -fsSL "$url" | tar "$taropt" "$@" -C "$dest"
}

_try_tree() {  # api where field url_tmpl workdir dest keep clean
  local ver url d k
  ver=$(resolve "$1" "$2" "$3") || return 1
  url=$(_subst "$4" "$ver") || return 1
  _download "$url" "$5" --strip-components=1 || return 1
  for d in $8; do rm -rf "${6:?}/${d}"; done
  mkdir -p "$6"
  for k in $7; do
    if [ -e "${5}/${k}" ]; then cp -a "${5}/${k}" "${6}/" || return 1; fi
  done
}

_try_bins() {  # api where field url_tmpl dir  src:dst...
  local api=$1 where=$2 field=$3 tmpl=$4 dir=$5; shift 5
  local ver url pair src dst
  ver=$(resolve "$api" "$where" "$field") || return 1
  url=$(_subst "$tmpl" "$ver") || return 1
  _download "$url" "$dir" || return 1
  for pair in "$@"; do
    src=$(_subst "${pair%%:*}" "$ver")
    dst=${pair##*:}
    install -m755 "${dir}/${src}" "${AGT_PREFIX}/bin/${dst}" || return 1
  done
}

# Install one tool with `_try_tree` or `_try_bins`. A failure stops the install
# when the tool is required; otherwise it warns and skips the tool. The hint names
# the host of the first URL fetched (the API, else the download URL).
install_tool() {  # name required tree|bins api where field url args...
  local name=$1 req=$2 mode=$3 api=$4 where=$5 field=$6 tmpl=$7; shift 7
  echo "Agent Box: installing ${name}..." >&2
  "_try_${mode}" "$api" "$where" "$field" "$tmpl" "${WORK}/${name}" "$@" && return 0
  local host=${api:-$tmpl}; host=${host#https://}; host=${host%%/*}
  if [ "$req" = required ]; then
    echo "Agent Box: ERROR -- ${name} install failed (${host} unreachable?)." >&2
    return 1
  fi
  echo "Agent Box: WARNING -- ${name} install failed (${host} blocked?); skipping." >&2
  skipped="${skipped} ${name}"
}

if [ "${AGT_DO_CORE}" = "1" ]; then
  skipped=
@CALLS@
  if [ -n "${skipped}" ]; then
    echo "Agent Box: core toolchain ready; skipped:${skipped} (retry later with agtbox.py update)." >&2
  fi
  date > "${AGT_STAMP}"  # the core toolchain is installed
fi

if [ -n "${AGT_NPM_PKGS}" ]; then
  echo 'Agent Box: installing the harness CLI...' >&2
  "${AGT_PREFIX}/bin/npm" install -g --prefix "${AGT_PREFIX}" --no-fund --no-audit ${AGT_NPM_PKGS}
fi
'''


def install_script(machine):
    """The install script for `machine`, assembled from the releases table."""
    consts, calls = releases.render(machine)
    return (_SCRIPT
            .replace("@CONSTS@", consts)
            .replace("@CALLS@", textwrap.indent(calls, "  ")))


def agt_env(packages, do_core):
    return [
        ("AGT_PREFIX", f"{core.HOME}/.local"),
        ("AGT_STAMP", core.STAMP),
        ("AGT_NPM_PKGS", " ".join(packages)),
        ("AGT_DO_CORE", "1" if do_core else "0"),
    ]


def ensure_tools(ctx, sandbox):
    """Install the core toolchain if its stamp is missing, and the harness's
    packages if its binary is missing. The install gets the run's env plus the
    AGT_* inputs."""
    home, harness = ctx.home, ctx.harness
    stamp = os.path.exists(home.host_path(core.STAMP))
    if stamp and os.path.lexists(home.host_path(harness.bin)):
        return
    print(f"Agent Box: setting up the toolchain in {home.root} (one-time)...", file=sys.stderr)
    pairs = list(ctx.env) + agt_env(harness.packages, do_core=not stamp)
    sandbox.install(ctx, install_script(sandbox.install_machine()), pairs)


def update_all(ctx, sandbox, packages):
    """Reinstall the core toolchain and `packages`."""
    pairs = list(ctx.env) + agt_env(packages, do_core=True)
    sandbox.install(ctx, install_script(sandbox.install_machine()), pairs)
