# Contributing

Work on a feature branch created from `develop`. Do not open a pull request against `main`. `develop` is the integration branch, and releases and hotfixes merge back into it through a pull request.

Keep each change to one logical unit. Before opening a pull request, run the checks listed under Development and Testing in the [README](README.md), then report any item you could not verify. Describe what changed and why in the commit message and pull request body. Changes that affect requirements or decisions should update the relevant SRS or ADR document.

Real provider credentials, paid API calls, and external services are tested only with credentials and scope the owner provides. Tests and fixtures use synthetic data and mock providers.
