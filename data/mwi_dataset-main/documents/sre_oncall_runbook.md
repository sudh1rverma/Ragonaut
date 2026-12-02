# MWI Infrastructure SRE On-Call Runbook (`sre_oncall_runbook.md`)

**Document ID:** RUN-INF-001  
**Version:** v3.4 (Updated Nov 2026 post-`INC-2026-020`)  
**Effective Date:** 2026-11-23  
**Owner:** Kabir Deshmukh (`EMP-015`), On-Call SRE Lead  
**On-Call Rotation Pool:** `EMP-015` (Lead), `EMP-013` (Ishaan Khanna), `EMP-044` (Ritika Srinivasan), `EMP-087` (Ananya Rao), `EMP-104` (Rohan Verma), `EMP-024` (Esha Singh), `EMP-053` (Pooja Shah)

---

## 1. On-Call Shift Structure & Paging Channels

MWI Infrastructure maintains 24/7 primary and secondary SRE coverage on weekly UTC rotations (Monday `00:00 UTC` handoff). December 2026 holiday coverage is coordinated by `EMP-015` via `EM-0143`.

- **Primary Alert Channel:** `#infra-alerts` (Alertmanager, Prometheus, PagerDuty webhooks)
- **Incident War Room:** `#incident-response` (SEV-1 / SEV-2 coordination)
- **Breach Governance Reference:** Always link `Data_Breach_Response_Playbook.pdf` (`SL-0283`) — **strict 2-hour user notification window** from `detected_at` for all SEV-1 data/security incidents!

---

## 2. Severity Classification & Initial Response SLA

| Severity | Examples | Ack SLA | Status Notification | Escalation Target |
| :--- | :--- | :--- | :--- | :--- |
| **SEV-1** | Public S3 PII/SDK leak (`INC-2026-019`), credential breach, full POP outage | 5 min | **<= 2 hours** (Users) + Immediate Legal/Comms | `EMP-015`, `EMP-002`, `EMP-050`, `EMP-125` |
| **SEV-2** | Single ingest node OOM (`INC-2026-020`), Redis failover (`INC-2026-009`), CDN cache miss (`INC-2026-008`), chat latency (`INC-2026-012`) | 10 min | <= 30 min internal/creator advisory | `EMP-015`, `EMP-022` |
| **SEV-3** | Background export timeout (`INC-2026-016`), VOD worker pod eviction (`INC-2026-014`) | 30 min | Next business sync | Assigned Service Owner |

---

## 3. Playbook 1: RTMP Ingest Node OOM Kill & `ERR_DROP_CONN` Burst (`INC-2026-020`)

### 3.1 Symptoms
- PagerDuty alert: `ERR_DROP_CONN` spike (> 100 drops / 5 min) in `rtmp_ingest.log`.
- Container exits with **`ExitCode 137`** (`SIGKILL` from Linux kernel OOM killer).
- `dmesg` shows: `Out of memory: Killed process <PID> (transcoder)`.

### 3.2 Immediate Mitigation (< 5 Minutes)
1. **Isolate & Drain Node:** Shift BGP anycast weight to `0` on the impacted host (e.g., `ingest-bom-03`) so broadcasters reconnect cleanly to `ingest-bom-01`, `02`, and `04`:
   ```bash
   mwi-ctl anycast drain --node ingest-bom-03 --reason "INC-OOM-TRIAGE"
   ```
2. **Capture Forensic Heap & Cgroup Telemetry Before Rollback (`EM-0055`):**
   - Preserve `dmesg -T | grep -i -E 'oom|killed process'` output.
   - Export cgroup RSS & slab gauges from Prometheus (`cgroup_memory_rss_bytes`, `transcoder_ringbuf_alloc_bytes`).
   - If reproducing on staging mirror (`EM-0100`), capture Jemalloc/Valgrind heap-profile diffs across 10-minute disconnect churn cycles:
   ```bash
   jeprof --show_bytes --pdf /usr/local/bin/mwi-transcoder /var/log/mwi/jeprof.*.heap > /tmp/transcoder_leak.pdf
   ```
3. **Rollback to Verified Stable Image:** Revert candidate build (e.g., `v4.2.1-rc2`) to known-good version (`v4.1.8` or `v4.2.2`) and verify flat RSS before returning node to BGP pool.

---

## 4. Playbook 2: Unauthorized S3 Bucket ACL Exposure (`INC-2026-019`)

1. **Lock Bucket Immediately:**
   ```bash
   aws s3api put-bucket-acl --bucket mwi-staging-webrtc-sdk-01 --acl private
   ```
2. **Verify `cloud_acl_audit.json`:** Identify the `PUT_BUCKET_ACL` actor IP (`10.42.x.x`), cross-check `role_permissions` (`prod-sec-admin`), and grep all external `GET_OBJECT` source IPs (e.g., `198.51.100.77`).
3. **Block External IP at WAF & CloudFront** immediately.
4. **Forced RTMP Stream-Key Rotation:** Execute batch key rotation across impacted creators and confirm `STREAM_KEY_ROTATED` event count in `rtmp_ingest.log`.
5. **Clock Check:** Immediately page Legal (`EMP-050`) and Comms (`EMP-125`) in `#incident-response` to meet the mandatory **2-hour user notification window**.

---

## 5. Playbook 3: Auth Token Redis Sentinel Failover (`INC-2026-009`)

1. Verify Sentinel quorum (`down-after-milliseconds` = 10s) promoted replica `redis-auth-02` cleanly.
2. Check Prometheus `redis_rdb_bgsave_duration_ms` (< 400ms alert threshold per `EM-0010`, `EM-0011`).
3. Confirm RDB persistence remains pinned strictly to the non-serving backup replica with Transparent Huge Pages disabled.

---

## 6. Playbook 4: Live Chat WebSocket Shard Latency (`INC-2026-012`)

1. Inspect p95 chat fan-out latency in Grafana (healthy baseline: `25–35ms`; alert > `800ms`).
2. Check chat-gateway logs for consistent-hashing shard rebalance loops (`cgw-*`).
3. Apply sticky shard-epoch pin on high-fanout rooms (> 10k concurrent subscribers) and verify drop back below 40ms.

---

## 7. WireGuard Zero-Trust Bastion & Workstation Checks (`PRJ-12`)

- All SRE bastion logins require active FIDO2 hardware MFA over `10.42.4.0/24` or `10.42.8.0/24` (`auth_access.log`).
- Refresh expired 12h WireGuard certificates via `mwi-vpn auth --refresh` (`EM-0077`).


---

## 8. Playbook 5: CDN Edge Cache Miss & Diwali Leaderboard Stampede (`INC-2026-008` / `INC-2026-017`)

1. **CDN Edge Cache Miss (`INC-2026-008`):**
   - Check Prometheus `streamcdn_edge_cache_hit_ratio` (healthy >= 92%; alert < 80%).
   - Inspect sample edge access logs for unstripped query params (`_token_ts`, `viewer_id`) fragmenting cache keys.
   - Coordinate with `billing@streamcdn-net.in` NOC to revert cache-key normalization rule and purge fragmented edge keys.
2. **Leaderboard Cache Stampede (`INC-2026-017`):**
   - Enable single-flight cache mutex (`leaderboard:diwali:lock`) in Redis so concurrent misses coalesce onto one DB read.
   - Verify Redis CPU stays below 60% during `PRJ-07` peak hours (`12:00–20:00 UTC`).

---

## 9. On-Call Handoff & Postmortem SLA Checklist

- **Weekly Rotation Handoff:** Conducted Mondays at `06:00 UTC` between outgoing and incoming primary SREs (`EMP-015`, `EMP-013`, `EMP-044`, `EMP-087`, `EMP-104`).
- **Incident Logging:** Every `SEV-1` and `SEV-2` event MUST have an accurate row in `incidents` (`incident_id`, `title`, `severity`, `detected_at`, `notified_at`, `owner_id`).
- **Postmortem Publication:** Draft postmortem (`Incident_Postmortem_YYYY_NNN_*.pdf`) due within 72 hours of incident closure; action items tracked in sprint backlog until verified complete.
