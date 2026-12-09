# Security

## Scope and boundaries

This repository holds reviewed source code for OpenClaw Lab. It is not the running system, PROJECT SYNC, or a storage location for production configuration, agent memory, logs, databases, backups, or runtime data.

Do not connect this repository or its contents to the VPS as part of repository initialization. No deployment or infrastructure configuration belongs here unless separately reviewed and explicitly approved.

## Secret handling

- Never commit passwords, API keys, access tokens, private keys, certificates, session cookies, or credential-bearing URLs.
- Keep local environment and host-specific configuration out of version control. Share only sanitized examples that contain placeholders.
- Use approved secret storage and grant credentials the minimum access and lifetime needed.
- Review staged changes for secrets and sensitive data before every commit.
- If a secret is exposed, revoke or rotate it promptly and remove it from repository history where practical. Deleting the file in a later commit does not invalidate an exposed secret.

## Safe changes

- Review source and dependencies before introducing them.
- Avoid collecting or storing personal, operational, or production data in this repository.
- Report suspected vulnerabilities privately to the repository owner; do not publish exploit details or sensitive data in public issues.
