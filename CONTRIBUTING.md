# Contributing

Thank you for your interest in Isengard.

**Issues are welcome.** Report bugs, interoperability problems (a DICOM file, a viewer or a tool that does not work with
Isengard's DICOMweb or REST API) and feature requests as GitHub issues. **Never attach files that contain patient data**:
anonymize them first, or describe the problem with the DICOM attributes involved.

**Pull requests are welcome too.** Before opening one:

- run the linter and the formatter, and the tests:
  ```bash
  uv run ruff check
  uv run ruff format --check
  uv run python manage.py test
  ```
  Some tests need a local Orthanc on port 8042 (`docker compose up -d orthanc`).
- include the migrations when a model changes;
- keep Orthanc the source of truth: Isengard never deletes data in Orthanc when a series is removed from an album.

By submitting a contribution, you agree that it is licensed under the GNU Affero General Public License version 3
([LICENSE](LICENSE)), the license of Isengard, and you certify that you have the right to submit it under that license
(the [Developer Certificate of Origin](https://developercertificate.org/)). Sign your commits with `git commit -s`.

Security vulnerabilities must not be reported in public issues: see [SECURITY.md](SECURITY.md).
