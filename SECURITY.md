# Security policy

AgentConvoy runs commands on your machines over SSH and installs hooks that run on every step your agents take, so security reports are taken seriously.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately through [GitHub's security advisories](https://github.com/laribeirojr/agentconvoy/security/advisories/new). Include what you found, how to reproduce it and what an attacker could do with it. You will get an answer within a week.

## Supported versions

Only the latest release receives fixes.

## Design notes

- Remote machines are reached with your own SSH configuration and keys, in batch mode, without prompts. AgentConvoy never stores passwords.
- The phone notification topic works as a password: anyone who knows it can read the notices. Notices carry only agent, machine and project names, never the task text.
- The event log and session files are created with owner-only permissions and are kept out of git.
