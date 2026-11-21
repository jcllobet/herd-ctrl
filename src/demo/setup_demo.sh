#!/bin/sh
set -eu
DIR=${1:?usage: setup_demo.sh DIR}
APP=$(cd "$(dirname "$0")/app" && pwd -P)
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY
mkdir -p "$DIR"
DIR=$(cd "$DIR" && pwd -P)
REMOTE=$DIR/remote.git

if [ ! -e "$REMOTE" ]; then
  rm -rf "$REMOTE.partial" "$DIR/seed.partial"
  git init -q --bare -b main "$REMOTE.partial"
  mkdir "$DIR/seed.partial"
  cp -R "$APP/." "$DIR/seed.partial/"
  git -C "$DIR/seed.partial" init -q -b main
  git -C "$DIR/seed.partial" add -A
  git -C "$DIR/seed.partial" -c user.name="Pastor demo" -c user.email=demo@pastor.invalid \
    -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -q -m "Add the payments service"
  git -C "$DIR/seed.partial" push -q "$REMOTE.partial" main
  rm -rf "$DIR/seed.partial"
  mv "$REMOTE.partial" "$REMOTE"
fi

for pair in jesus:Jesus jan:Jan; do
  owner=${pair%%:*}
  clone=$DIR/$owner-proj
  if [ ! -e "$clone" ]; then
    rm -rf "$clone.partial"
    git clone -q "$REMOTE" "$clone.partial"
    mv "$clone.partial" "$clone"
  fi
  origin=$(git -C "$clone" remote get-url origin 2>/dev/null || true)
  if [ "$origin" != "$REMOTE" ]; then
    echo "$clone is not a clone of $REMOTE. Move it away and rerun." >&2
    exit 1
  fi
  git -C "$clone" config user.name "${pair#*:}"
  git -C "$clone" config user.email "$owner@pastor-demo.invalid"
done

echo "remote  $REMOTE"
echo "jesus   $DIR/jesus-proj"
echo "jan     $DIR/jan-proj"
