# Dreaming-SLP

Implementation branch for a local-first SLP extension for Orca, targeting Linux and Windows. Voice is out of scope.

## Portable checks

Install Python 3.12+, then run on Linux or Windows:

    python -m unittest discover -s tests -v

These checks exercise the transactional foundation. They do not certify an installed Orca build, native provider sessions, or remote account migration. See `docs/acceptance.md` for evidence status.
