# Media Wave Interactive Pvt. Ltd.

Welcome to the **RAG-Quest 2026** enterprise investigation dataset for **Media Wave Interactive Pvt. Ltd. ("MWI")**.

---

## About Media Wave Interactive

**Media Wave Interactive Pvt. Ltd.**  is an Indian interactive live-streaming platform for gaming, IRL, and esports creators, headquartered in Bengaluru with live-video ingestion and CDN operations centered in Mumbai.

* **Streaming & Delivery:** Creators broadcast over RTMP/RTMPS with adaptive HLS playback, ultra-low-latency WebRTC features, and moderated live chat.
* **Creators & Agencies:** The platform hosts creators across **Partner**, **Affiliate**, and **Standard** tiers, many represented by external talent management agencies.
* **Monetization (`INR` / `₹`):** Revenue flows through tier-based ad-revenue splits, channel subscriptions, prepaid **MWI Gems** virtual currency packs, and real-time **Super-Crown** viewer gifts, reconciled into periodic creator payouts.
* **Departments:** Infrastructure, Engineering, Partnerships, Trust & Safety, Finance, Legal, Product, Communications, and HR.

---

## Dataset Scope & Conventions

* **Time Window:** `2026-07-01T00:00:00Z` to `2026-11-25T23:59:59Z`
* **Timezone:** Strict **UTC** (`YYYY-MM-DDTHH:MM:SSZ` ISO-8601) across all sources
* **Currency:** Indian Rupees (**`INR`** / **`₹`**)

---

## Repository Contents

```text
.
├── README.md
├── database/   # SQLite database (mwi_enterprise.db): org directory, creators, transactions, payouts, operations
├── logs/       # System, ingest, cloud ACL, moderation, payment gateway, and auth logs (.log, .csv, .json)
├── emails/     # Corporate email threads (emails.json) and external attachments/
├── slack/      # Channel metadata (channels.json), user directory (users.json), and messages (messages.json)
└── documents/  # Company policies, architecture specs, SOPs, postmortems, town halls, and runbooks (.pdf, .docx, .md, .txt)
```

---

## Citation Format

All investigation answers should back every claim with exact cross-source citations:

| Source | Format | Example |
| :--- | :--- | :--- |
| **Documents** | `[DOC: <filename>#p<page>]` *(or section)* | `[DOC: MWI_Creator_Monetization_Policy_v4.pdf#p2]` |
| **SQLite** | `[SQL: <table>:<primary_key>]` | `[SQL: employees:EMP-001]` |
| **Logs** | `[LOG: <filename>:<line_number>]` | `[LOG: cloud_acl_audit.json:1]` |
| **Emails** | `[EMAIL: <email_id>]` | `[EMAIL: EM-0001]` |
| **Slack** | `[SLACK: <message_id>]` | `[SLACK: SL-0001]` |
