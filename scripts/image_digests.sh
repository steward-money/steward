#!/usr/bin/env bash
# The digests a release signs, for .github/workflows/release.yml, checked against the digests this run built.
#
#   scripts/image_digests.sh check   ghcr.io/<owner>/<image>       <amd64 digest> <arm64 digest>
#   scripts/image_digests.sh verify  ghcr.io/<owner>/<image>:<tag> <amd64 digest> <arm64 digest> <index digest>
#   scripts/image_digests.sh confirm ghcr.io/<owner>/<image>:<tag> <index digest>
#
# The amd64 and arm64 digests are the ones this run's image jobs pushed (build-push-action's digest output, handed on
# as artifacts). With sbom and provenance on, each is a one-platform index: the image's manifest and its attestation
# manifests.
#
# check and verify read each of those digests from the registry (docker buildx imagetools inspect --raw), refuse bytes
# whose sha256 isn't that digest, and refuse unless each holds exactly one image, of the platform its argument names,
# and the two differ. Then:
#   check   asks imagetools for the index it would make from the two (create --dry-run, which pushes nothing). It
#           refuses unless that index holds exactly the two indexes' entries, and prints its digest: the sha256 of the
#           bytes imagetools would push, which is what it prints less the newline it adds. The workflow runs check for
#           every image before any tag moves.
#   verify  reads the tag's index once and refuses unless the sha256 of exactly those bytes is the index digest check
#           printed, and unless it holds exactly the two indexes' entries. Then it prints three lines, in this order:
#             <ref> <index digest>
#             <ref> <amd64 image digest> linux/amd64
#             <ref> <arm64 image digest> linux/arm64
#   confirm reads the tag once and refuses unless the sha256 of its bytes is the index digest. It prints nothing.
# Exactly the entries means the amd64 image, the arm64 image and their attestations, each once, and nothing else.
# On any refusal it prints nothing on stdout and exits 1 with the reason on stderr, so nothing is signed or listed.
set -euo pipefail

usage() {
  echo "usage: image_digests.sh check ghcr.io/<owner>/<image> <amd64 digest> <arm64 digest>" >&2
  echo "       image_digests.sh verify ghcr.io/<owner>/<image>:<tag> <amd64 digest> <arm64 digest> <index digest>" >&2
  echo "       image_digests.sh confirm ghcr.io/<owner>/<image>:<tag> <index digest>" >&2
  exit 1
}
die() {
  echo "image_digests: $*" >&2
  exit 1
}

name='[a-z0-9]+([._-][a-z0-9]+)*'
repo="^${name}(/${name})+$"
tag='^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'
sha256='^sha256:[0-9a-f]{64}$'
mode="${1:-}"
case "$mode $#" in
  "check 4")
    ref="$2" amd64="$3" arm64="$4"
    [[ "$ref" =~ $repo ]] || usage
    image="$ref"
    ;;
  "verify 5" | "confirm 3")
    ref="$2"
    image="${ref%:*}"
    [[ "$ref" == *:* && "$image" =~ $repo && "${ref##*:}" =~ $tag ]] || usage
    if [ "$mode" = verify ]; then
      amd64="$3" arm64="$4" expected="$5"
    else
      expected="$3"
    fi
    [[ "$expected" =~ $sha256 ]] || die "the index digest '$expected' isn't sha256:<64 hex>"
    ;;
  *) usage ;;
esac

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# The bytes the registry holds at a ref, exactly: --raw prints them with no newline added.
fetch() {
  docker buildx imagetools inspect "$1" --raw > "$2" || die "can't read $1"
}

sha_of() {
  local sum
  sum="$(sha256sum "$1")"
  echo "sha256:${sum%% *}"
}

# The tag's bytes, read once, must be the index checked before any tag moved.
read_tag() {
  fetch "$ref" "$work/index.json"
  local got
  got="$(sha_of "$work/index.json")"
  [ "$got" = "$expected" ] || die "$ref is $got, not the index checked for linux/amd64 and linux/arm64, $expected"
}

if [ "$mode" = confirm ]; then
  read_tag
  exit 0
fi

for pair in "linux/amd64 $amd64" "linux/arm64 $arm64"; do
  [[ "${pair#* }" =~ $sha256 ]] || die "the ${pair%% *} digest '${pair#* }' isn't sha256:<64 hex>"
done
[ "$amd64" != "$arm64" ] || die "linux/amd64 and linux/arm64 have the same digest, $amd64"

# One "<os>/<arch>[/<variant>] <digest>" line per entry of an index, attestations as unknown/unknown; linux/arm64/v8 is
# linux/arm64, as containerd counts it. Refuses a document that isn't an index.
entries() {
  jq -r '
    if (.manifests | type) != "array" then error("not an index") else . end
    | .manifests[]
    | (.platform // {}) as $p
    | (($p.os // "") + "/" + ($p.architecture // "")
       + (if ($p.variant // "") == "" or ($p.architecture == "arm64" and $p.variant == "v8") then ""
          else "/" + $p.variant end)) + " " + (.digest // "")' "$1" 2> /dev/null
}

# A platform index this run pushed: read by digest, the bytes checked against the digest, one image of the platform.
# Sets found to the image's digest and adds every entry to want.
want=()
found=""
build() {
  local platform="$1" digest="$2" file="$work/${1#linux/}.json" rows images
  fetch "${image}@${digest}" "$file"
  [ "$(sha_of "$file")" = "$digest" ] || die "${image}@${digest} came back as bytes with another digest"
  rows="$(entries "$file")" || die "${image}@${digest}, the $platform build, isn't an index"
  images="$(awk '$1 != "unknown/unknown"' <<< "$rows")"
  if [ "$(wc -l <<< "$images")" -ne 1 ] || [ "${images%% *}" != "$platform" ] || ! [[ "${images#* }" =~ $sha256 ]]; then
    die "${image}@${digest} holds [$(cut -d' ' -f1 <<< "$rows" | paste -sd' ')], not one $platform image" \
      "(linux/amd64 and linux/arm64 are handed on separately)"
  fi
  mapfile -t -O "${#want[@]}" want <<< "$rows"
  found="${images#* }"
}

build linux/amd64 "$amd64"
image_amd64="$found"
build linux/arm64 "$arm64"
image_arm64="$found"
[ "$image_amd64" != "$image_arm64" ] || die "linux/amd64 and linux/arm64 hold the same image, $image_amd64"

# An index holds exactly this run's entries: the same lines, each as many times, whatever the order.
exactly() {
  local file="$1" what="$2" rows
  rows="$(entries "$file")" || die "$what isn't an index of linux/amd64 and linux/arm64"
  if [ "$(sort <<< "$rows")" != "$(printf '%s\n' "${want[@]}" | sort)" ]; then
    die "$what holds [$(cut -d' ' -f1 <<< "$rows" | paste -sd' ')]," \
      "not exactly this run's linux/amd64 $image_amd64 and linux/arm64 $image_arm64 and their attestations"
  fi
}

if [ "$mode" = check ]; then
  docker buildx imagetools create --dry-run "${image}@${amd64}" "${image}@${arm64}" > "$work/dry.out" \
    || die "imagetools can't join ${image}@${amd64} and ${image}@${arm64}"
  # buildx prints the index it would push and then a newline (fmt.Printf("%s\n", dt)); the digest is of the index.
  [ "$(tail -c 1 "$work/dry.out" | od -An -tx1 | tr -d ' \n')" = "0a" ] \
    || die "the dry run for $image doesn't end in the newline buildx adds, so its digest is unknown"
  head -c -1 "$work/dry.out" > "$work/join.json"
  exactly "$work/join.json" "the index imagetools would make for $image"
  sha_of "$work/join.json"
  exit 0
fi

read_tag
exactly "$work/index.json" "$ref ($expected)"
printf '%s\n' "$ref $expected" "$ref $image_amd64 linux/amd64" "$ref $image_arm64 linux/arm64"
