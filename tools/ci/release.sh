#!/bin/sh
# What a release checks and publishes (.github/workflows/release.yml). Runs
# anywhere:
#   tools/ci/release.sh check   vX.Y.Z[-test] origin/main
#   tools/ci/release.sh archive vX.Y.Z dist
set -eu

fail() { echo "release: $*" >&2; exit 1; }

[ $# -eq 3 ] || fail "usage: release.sh check TAG BRANCH | archive TAG FOLDER"
tag=$2
version=$(echo "$tag" | sed -nE 's/^v([0-9]+\.[0-9]+\.[0-9]+)(-test)?$/\1/p')
[ -n "$version" ] || fail "$tag is not vX.Y.Z or vX.Y.Z-test"

# The version's section of the changelog, without its heading.
notes() {
    awk -v v="$version" '/^## /{on = ($2 == v); next} on' CHANGELOG.md
}

case $1 in
check)
    [ "$(git rev-parse HEAD)" = "$(git rev-parse "$tag^{commit}")" ] || fail "$tag is not what is checked out"
    case $tag in
    *-test) ;; # from any branch, before the changelog is written
    *)
        git merge-base --is-ancestor HEAD "$3" || fail "$tag is not on $3"
        [ -n "$(notes)" ] || fail "CHANGELOG.md has no section '## $version'"
        grep -q "^version=$version\$" library.properties || fail "library.properties is not at $version"
        grep -q "SMOL_TZINFO_VERSION \"$version\"" src/SmolTzinfo.h || fail "src/SmolTzinfo.h is not at $version"
        ;;
    esac
    echo "$tag: checks pass"
    ;;
archive)
    mkdir -p "$3"
    name=smol_tzinfo-$version
    git archive --format=tar.gz --prefix="$name/" -o "$3/$name.tar.gz" "$tag"
    (cd "$3" && sha256sum "$name.tar.gz" >SHA256SUMS && cat SHA256SUMS)
    notes >dist-notes.md
    ;;
*) fail "unknown command $1" ;;
esac
