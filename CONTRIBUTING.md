# Contributing

Bug reports, reproducible examples, documentation improvements and small patches are welcome.

1. Search existing issues; open a new one if needed. Describe the use case, expected and actual result, Linux distribution and Python version.
2. For a nontrivial change, discuss the design in an issue before implementing it.
3. Fork the repository, create a topic branch, and keep the change focused.
4. Test as an ordinary Linux user, using a new private temporary state directory:
   ```sh
   python3 -I -B test_regressions.py
   python3 -I -B zp9-coord self-test
   python3 -I -B examples/demo.py
   ```
5. If a file covered by the source manifest changes, regenerate it using
   `sha256sum .gitignore LICENSE README.md SECURITY.md install.py test_regressions.py zp9-coord zp9_coord_daemon.py > SHA256SUMS.txt`.
6. Open a pull request explaining why the change is needed and how you tested it. Contributions are submitted under the project's MIT license. Only submit material you have the right to contribute.

Do not send private databases, credentials, internal paths, real actor identities, audit exports or production data. Use synthetic examples. Report security issues as described in [SECURITY.md](SECURITY.md).

The maintainer aims to review contributions as time permits; there is no guaranteed response time.
