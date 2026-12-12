#!/bin/bash
# Run with the Rocq 9.3.0 OCaml toolchain on PATH.
set -eu
if [[ $# != 1 ]] || [[ $(rocq --version) != 'The Rocq Prover, version 9.3.0'$'\n'* ]]; then
  echo 'Usage with the Rocq 9.3.0 toolchain: build_adapter.sh NEW_DIRECTORY' >&2
  exit 2
fi
src=$(cd -- "${0%/*}" && pwd -P)
mkdir -- "$1"
cd -- "$1"
cp -- "$src/audit_93.ml" .
ocamlfind ocamlopt -package rocq-runtime.vernac -shared -o audit_93.cmxs audit_93.ml
