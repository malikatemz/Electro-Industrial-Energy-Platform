# Energy Platform — Security Artifact Pack

---

## 1. Sigma Rule — API Abuse & Unauthorized Access

```yaml
title: Electro-Industrial Energy Platform API Abuse
id: e3a1f290-7b4c-4d88-a912-bc34f0e2d781
status: production
description: Detects unauthorized access attempts, missing API key auth, and anomalous
  forecast/optimize endpoint activity on the energy platform FastAPI backend.
author: Security Engineering
date: 2026-04-23
logsource:
  category: webserver
  product: fastapi
  service: energy-platform
detection:
  selection_unauth:
    cs-uri-stem|contains:
      - '/forecast'
      - '/optimize'
      - '/health'
    sc-status:
      - 401
      - 403
  selection_missing_key:
    cs-uri-stem|contains:
      - '/forecast'
      - '/optimize'
    cs-headers|not contains: 'x-api-key'
    sc-status: 200
  selection_brute:
    sc-status: 401
    cs-ip: '*'
  timeframe_brute: 5m
  condition: selection_unauth OR selection_missing_key OR (selection_brute | count() by cs-ip > 10)
falsepositives:
  - Health check probes from internal monitoring (filter by known monitoring IPs)
  - First-run developer environments before API key is configured
level: high
tags:
  - attack.initial_access
  - attack.t1190
  - attack.credential_access
  - attack.t1110
fields:
  - cs-ip
  - cs-uri-stem
  - sc-status
  - cs-headers
  - cs-method
```

---

## 2. YARA Rule — Malicious Payload / Model Artifact Tampering

```yara
rule EnergyPlatform_ModelTampering
{
    meta:
        description     = "Detects tampered or maliciously crafted joblib model artifacts for the energy platform ML pipeline"
        author          = "Security Engineering"
        date            = "2026-04-23"
        reference       = "app/pipeline/train.py — model persistence via joblib"
        severity        = "critical"

    strings:
        // Joblib pickle magic with unusual nested reduce calls (RCE via pickle)
        $pickle_reduce    = { 63 6F 70 79 5F 72 65 67 ?? ?? 52 }
        $os_system        = "os.system" ascii nocase
        $subprocess_call  = "subprocess.call" ascii nocase
        $eval_exec        = /eval\s*\(|exec\s*\(/ ascii
        $reverse_shell    = /socket\.connect|\/bin\/sh|\/bin\/bash/ ascii
        $joblib_magic     = { 80 04 95 } // joblib 1.x pickle protocol header
        $unexpected_import = "__import__" ascii

    condition:
        $joblib_magic and (
            $pickle_reduce or
            $os_system or
            $subprocess_call or
            $eval_exec or
            $reverse_shell or
            $unexpected_import
        )
}

rule EnergyPlatform_DataExfil
{
    meta:
        description = "Detects scripts attempting bulk export of energy forecast data or CSV datasets"
        severity    = "high"

    strings:
        $bulk_read    = /pd\.read_csv|open\(.+[rR]\)/ ascii
        $net_send     = /requests\.post|urllib|socket\.send/ ascii
        $b64_encode   = "base64.b64encode" ascii
        $data_path    = "data/generate_dataset" ascii nocase

    condition:
        $data_path and $bulk_read and ($net_send or $b64_encode)
}
```

---

## 3. CIS Hardening Guide — Ubuntu + Docker (Energy Platform)

**Target OS:** Ubuntu 22.04 LTS (WSL2 / bare metal)
**Scope:** FastAPI backend container + host OS

### 3.1 Host OS Hardening

```bash
# CIS 1.1 — Disable unused filesystems
echo "install cramfs /bin/true"   | sudo tee /etc/modprobe.d/cis.conf
echo "install freevxfs /bin/true" | sudo tee -a /etc/modprobe.d/cis.conf
echo "install jffs2 /bin/true"    | sudo tee -a /etc/modprobe.d/cis.conf

# CIS 1.5 — Secure boot settings (GRUB password)
sudo grub-mkpasswd-pbkdf2  # Set password, then:
# Add to /etc/grub.d/40_custom:
# set superusers="admin"
# password_pbkdf2 admin <hash>

# CIS 3.1 — Disable IP forwarding (unless needed for Docker routing)
echo "net.ipv4.ip_forward = 0" | sudo tee /etc/sysctl.d/60-cis.conf
sudo sysctl -p /etc/sysctl.d/60-cis.conf

# CIS 3.3 — Disable ICMP redirects
echo "net.ipv4.conf.all.accept_redirects = 0"    | sudo tee -a /etc/sysctl.d/60-cis.conf
echo "net.ipv4.conf.default.send_redirects = 0"  | sudo tee -a /etc/sysctl.d/60-cis.conf

# CIS 4.1 — UFW firewall: only allow ports 8000 (API) and 8501 (Streamlit)
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 8000/tcp comment "FastAPI"
sudo ufw allow 8501/tcp comment "Streamlit"
sudo ufw enable

# CIS 5.2 — SSH hardening
sudo sed -i 's/#PermitRootLogin.*/PermitRootLogin no/'        /etc/ssh/sshd_config
sudo sed -i 's/#PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
sudo sed -i 's/#MaxAuthTries.*/MaxAuthTries 3/'               /etc/ssh/sshd_config
sudo systemctl restart sshd

# CIS 6.1 — Permissions on sensitive config
chmod 600 .env
chmod 640 app/core/config.py
chown root:root requirements.txt
```

### 3.2 Docker / Container Hardening

```dockerfile
# Hardened Dockerfile additions
FROM python:3.11-slim

# CIS Docker 4.1 — Non-root user
RUN groupadd -r energyapp && useradd -r -g energyapp energyapp

# CIS Docker 4.6 — Add HEALTHCHECK
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

# CIS Docker 5.3 — Read-only root filesystem where possible
# Run with: docker run --read-only --tmpfs /tmp ...

WORKDIR /app
COPY --chown=energyapp:energyapp . .
RUN pip install --no-cache-dir -r requirements.txt

USER energyapp
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

```bash
# CIS Docker 2.2 — Run with security options
docker run \
  --read-only \
  --tmpfs /tmp \
  --cap-drop ALL \
  --cap-add NET_BIND_SERVICE \
  --security-opt no-new-privileges \
  --env-file .env \
  energy-platform:latest
```

---

## 4. IR Runbook — API Key Compromise / Unauthorized Forecast Access

**Scenario:** Production API key leaked or brute-forced; attacker making unauthorized
calls to `/forecast` or `/optimize` endpoints.

### Phase 1 — Detection (0–5 min)
- [ ] Alert fires: >10 × 401 from single IP **or** valid requests with unknown key
- [ ] Confirm in access logs: `grep "401\|403" /var/log/nginx/access.log | tail -50`
- [ ] Check if `APP_ENV=production` and `REQUIRE_API_KEY=true` are set
- [ ] Identify source IPs, timestamps, and affected endpoints

### Phase 2 — Containment (5–15 min)
- [ ] Rotate `API_KEY` immediately: `export API_KEY=$(openssl rand -hex 32)`
- [ ] Restart the API container: `docker restart energy-platform`
- [ ] Block attacker IP at UFW: `sudo ufw deny from <ATTACKER_IP> to any`
- [ ] If HTTPS is not enforced, enable `ENFORCE_HTTPS=true` and redeploy
- [ ] Revoke and regenerate any Streamlit dashboard access tokens

### Phase 3 — Investigation (15–60 min)
- [ ] Pull full request logs for the compromised key's usage window
- [ ] Determine if `/optimize` was called — check for workload shift manipulation
- [ ] Review `data/` directory for unauthorized CSV exports or modifications
- [ ] Check `artifacts/` for any modified `.joblib` model files (compare hashes)
- [ ] Run YARA scan: `yara energy_platform.yar artifacts/`

### Phase 4 — Recovery (1–4 hrs)
- [ ] Deploy fresh container from clean image with new API key
- [ ] Retrain ML model if artifacts were touched: `python app/pipeline/train.py`
- [ ] Regenerate dataset if source data was accessed: `python data/generate_dataset.py`
- [ ] Re-run full test suite: `pytest -q && python dev_loop.py`
- [ ] Confirm `/health` returns 200 with correct model version

### Phase 5 — Post-Incident
- [ ] Document timeline and root cause
- [ ] Add IP to deny-list in firewall rules
- [ ] Enable API key rotation schedule (30-day max lifetime)
- [ ] Add API key audit logging to `app/core/logging_config.py`

---

## 5. K8s NetworkPolicy — Zero-Trust for Energy Platform

```yaml
# Deny all ingress/egress by default
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: energy-platform
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress

---
# Allow ingress to FastAPI only from ingress controller
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-api-ingress
  namespace: energy-platform
spec:
  podSelector:
    matchLabels:
      app: energy-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000

---
# Allow Streamlit dashboard to call FastAPI internally only
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dashboard-to-api
  namespace: energy-platform
spec:
  podSelector:
    matchLabels:
      app: energy-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: energy-dashboard
      ports:
        - protocol: TCP
          port: 8000

---
# Allow API egress only to internal data store (no internet)
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: api-egress-internal-only
  namespace: energy-platform
spec:
  podSelector:
    matchLabels:
      app: energy-api
  policyTypes:
    - Egress
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: energy-datastore
      ports:
        - protocol: TCP
          port: 5432
    # Allow DNS
    - ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53

---
# Allow Streamlit dashboard ingress from users only
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dashboard-ingress
  namespace: energy-platform
spec:
  podSelector:
    matchLabels:
      app: energy-dashboard
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8501
```

---

## 6. CI/CD Security Pipeline — GitHub Actions

**Stack:** GitHub Actions + Bandit (SAST) + Trivy (container scan) + detect-secrets

```yaml
name: Energy Platform — Security Pipeline

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main]

jobs:

  sast:
    name: Static Analysis (Bandit)
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install Bandit
        run: pip install bandit[toml]

      - name: Run Bandit SAST
        run: |
          bandit -r app/ \
            -ll \
            -ii \
            --exclude app/tests \
            -f json \
            -o bandit-report.json
        continue-on-error: false

      - name: Upload Bandit Report
        uses: actions/upload-artifact@v4
        with:
          name: bandit-report
          path: bandit-report.json

  secret-detection:
    name: Secret Detection
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - name: Install detect-secrets
        run: pip install detect-secrets

      - name: Scan for secrets
        run: |
          detect-secrets scan \
            --baseline .secrets.baseline \
            --exclude-files '\.gitignore|requirements\.txt'

      - name: Audit baseline
        run: detect-secrets audit .secrets.baseline --report

  dependency-audit:
    name: Dependency Vulnerability Scan
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install pip-audit
        run: pip install pip-audit

      - name: Audit dependencies
        run: |
          pip-audit \
            -r requirements.txt \
            --format json \
            -o pip-audit-report.json

      - name: Upload audit report
        uses: actions/upload-artifact@v4
        with:
          name: pip-audit-report
          path: pip-audit-report.json

  container-scan:
    name: Container Image Scan (Trivy)
    runs-on: ubuntu-latest
    needs: [sast, secret-detection]
    steps:
      - uses: actions/checkout@v4

      - name: Build Docker image
        run: docker build -t energy-platform:${{ github.sha }} .

      - name: Run Trivy vulnerability scanner
        uses: aquasecurity/trivy-action@master
        with:
          image-ref: energy-platform:${{ github.sha }}
          format: 'sarif'
          output: 'trivy-results.sarif'
          severity: 'CRITICAL,HIGH'
          exit-code: '1'

      - name: Upload Trivy results to GitHub Security
        uses: github/codeql-action/upload-sarif@v3
        with:
          sarif_file: 'trivy-results.sarif'

  model-artifact-integrity:
    name: ML Model Artifact Integrity Check
    runs-on: ubuntu-latest
    needs: [container-scan]
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install YARA
        run: sudo apt-get install -y yara

      - name: Scan model artifacts with YARA
        run: |
          if [ -d "artifacts/" ]; then
            yara -r energy_platform.yar artifacts/
          else
            echo "No artifacts directory — skipping model scan"
          fi

  run-tests:
    name: Test Suite
    runs-on: ubuntu-latest
    needs: [sast, secret-detection, dependency-audit]
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Install dependencies
        run: pip install -r requirements.txt

      - name: Run tests
        run: pytest -q

      - name: Run dev loop checks
        run: python dev_loop.py
```

---

## 7. Adversary Simulation Plan — SCATTERED SPIDER TTPs on Energy SaaS

**Threat Group:** SCATTERED SPIDER (UNC3944)
**Why relevant:** Targets SaaS platforms with API key theft, social engineering,
and cloud environment abuse — directly applicable to this platform's
`APP_ENV`, `API_KEY`, and Streamlit investor-facing dashboard.

**MITRE ATT&CK Mapping:**

| Phase | TTP | Technique ID |
|---|---|---|
| Reconnaissance | Scan public GitHub for API keys in commits | T1593.003 |
| Initial Access | SIM-swapping / MFA bypass on cloud account | T1078.004 |
| Credential Access | API key harvesting from `.env` / config files | T1552.001 |
| Execution | Malicious joblib model file (pickle RCE) | T1059.006 |
| Persistence | Backdoored `requirements.txt` dependency | T1195.001 |
| Exfiltration | Bulk export of forecast/energy CSV data | T1537 |
| Impact | Manipulate `/optimize` to cause grid workload miscalculation | T1565.001 |

### Exercise Plan

**Day 1 — Reconnaissance**
- Red: Search GitHub history for hardcoded `API_KEY` strings in commits
- Red: Map all exposed endpoints via `/openapi.json` (FastAPI auto-docs)
- Blue: Verify `APP_ENV=production` disables auto-docs (`/docs`, `/redoc`)

**Day 2 — Initial Access Simulation**
- Red: Attempt API calls without key, with expired key, with key from `.env.example`
- Red: Fuzz `/forecast` and `/optimize` with malformed JSON payloads
- Blue: Confirm 401/422 responses; verify rate limiting is active

**Day 3 — Credential Abuse**
- Red: Simulate leaked key scenario — make bulk `/forecast` calls and log behavior
- Blue: Confirm API key rotation procedure (IR Runbook Phase 2) executes < 15 min

**Day 4 — Execution / Payload**
- Red: Craft malicious `.joblib` file with embedded pickle payload (safe lab env only)
- Red: Attempt to replace `artifacts/demand_model.joblib` via API or repo access
- Blue: Run YARA scan; confirm integrity check in CI/CD pipeline catches it

**Day 5 — Exfiltration**
- Red: Attempt bulk download of `data/` CSVs via API or direct path traversal
- Blue: Confirm no path traversal in FastAPI routes; verify UFW blocks unexpected egress

**Day 6 — Impact**
- Red: Tamper with optimization parameters to produce invalid workload shift outputs
- Blue: Validate output sanity checks in `app/models/optimization.py` catch anomalies

**Day 7 — Purple Team Review**
- Joint debrief: gaps found, detections that fired, detections that missed
- Update Sigma rules with any new indicators discovered
- Prioritise top 3 fixes for sprint backlog

---

*Generated: 2026-04-23 | Platform: malikatemz/Electro-Industrial-Energy-Platform*
