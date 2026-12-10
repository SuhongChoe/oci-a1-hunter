# OCI Ampere A1 Auto-Provisioner (GitHub Actions)

Runs periodically via GitHub Actions to create an OCI Always-Free `VM.Standard.A1.Flex` (2 OCPU / 12 GB RAM) instance when capacity becomes available, then automatically disables itself upon success.

All credentials, keys, and resource OCIDs are stored strictly in GitHub Encrypted Secrets.
