# Security

Isengard manages medical images, which contain health data. If you find a vulnerability, report it privately: do not
open a public issue.

- Use GitHub's private vulnerability reporting (the "Report a vulnerability" button of the repository's Security tab).
- Include the version or commit, the configuration involved (settings module, sign-in method), and the steps to reproduce.

## Deployment

- Set a random `DJANGO_SECRET_KEY` and strong database and Orthanc passwords.
- Serve Isengard over HTTPS only: the session cookies are `Secure`. Put a TLS reverse proxy in front of the container's port
  8080, have it set `X-Forwarded-Proto: https`, and keep port 8080 reachable by that proxy only.
- Never expose Orthanc: its REST API bypasses Isengard's permissions.
- `dev.env` and `config.settings.dev` are for development only.
