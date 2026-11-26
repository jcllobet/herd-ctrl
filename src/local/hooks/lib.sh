url=${1:-${PASTOR_DAEMON_URL:-http://127.0.0.1:8788}}
key=${3:-${PASTOR_HOME:-$HOME/.pastor}/daemon.key}

call() {
  if [ -r "$key" ]; then
    curl -sf -m "$1" -X POST -H 'Content-Type: application/json' -H "@$key" --data-binary @- "$2" 2>/dev/null
  else
    curl -sf -m "$1" -X POST -H 'Content-Type: application/json' --data-binary @- "$2" 2>/dev/null
  fi
  case $? in
    0) return 0 ;;
    22) echo "Pastor: the daemon at $url refused this hook; the key in $key is missing or wrong. Run pastor install again." >&2
        return 1 ;;
    *) return 2 ;;
  esac
}
