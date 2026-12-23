# Rattle tests of `/btw`

`./run.sh` tests `../src/btw` from [Rattle](https://github.com/anthropics/rattle), Anthropic's Rust-like language with
proofs. The Rust modules are linked as they are (`image/`), behind one C function that takes an operation and JSON.

- These are tests, not proofs: Rattle takes the contract of foreign code at its word, so nothing here proves the Rust.
- x86-64 Linux with AVX2 only, and Bubblewrap. Not run by CI or by the installer.
- Anthropic publishes no built compiler and calls Rattle a research preview that is not maintained. `run.sh` says where
  an unofficial build is and accepts one file only: the one that independent bootstraps of the same commit all gave
  ([issue 13](https://github.com/anthropics/rattle/issues/13)). The compiler runs without the network.
- Nothing that ships depends on Rattle.
