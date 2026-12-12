#!/bin/bash
# The assurance driver is located from this launcher's own resolved path.
set -eu
case "$0" in
  */*) self=$(/usr/bin/realpath -e -- "$0") || exit 2 ;;
  *)
    echo "check_axioms.sh: invoke the launcher by path; it does not resolve the driver from PATH or the working directory" >&2
    exit 2
    ;;
esac
exec /usr/bin/python3 -I -B "${self%/*}/../assurance/audit.py" "$@"
