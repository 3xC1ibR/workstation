# Idea bank ingestion

This is a finite corpus artifact and a reusable command-line ingester. It does not install a service, schedule work, change browser data, or write Stoic bookmarks. The corpus is private; only the selected digest is published to the private document reader.

The implementation uses Python's standard library. Run it with the installed Python 3.12.7 interpreter, not macOS's built-in Python. Version-controlled source is in `workstation/tools/idea_bank`; the copies here accompany this dated corpus.

## Import and classify new links

```sh
/Users/walle/.pyenv/versions/3.12.7/bin/python3 \
  /opt/projects/out/reading-list-idea-bank-2026-12-12/ingest_links.py \
  --chrome-sync --enrich
```

For a Google Takeout `ReadingList.html`, exported HTML, or Safari URL text file, replace `--chrome-sync` with the file path. Pasted Safari links work through stdin:

```sh
pbpaste | /Users/walle/.pyenv/versions/3.12.7/bin/python3 \
  /opt/projects/out/reading-list-idea-bank-2026-12-12/ingest_links.py - --enrich
```

Safari's standard HTML bookmark export has a named option:

```sh
/Users/walle/.pyenv/versions/3.12.7/bin/python3 \
  /opt/projects/out/reading-list-idea-bank-2026-12-12/ingest_links.py \
  --safari-html "$HOME/Downloads/Safari Bookmarks.html" --enrich
```

The same option accepts a Safari export ZIP and reads only its `Bookmarks.html` member. It never reads or ingests `History.json`, and it does not access Safari's protected databases or require a TCC workaround. Chrome/Safari import commands also discover `~/Downloads/Safari Bookmarks.html` when present.

All bookmark entries retain `folder_path`, `folder_components`, and `source_tags` in their source observation, including filtered entries. Topic tags remain separate model annotations. To select only certain folders, add `--safari-folder 'to export' --safari-folder 'to export ipad'`; names and full folder paths match without regard to case. Omit those filters to import all folders.

```sql
SELECT json_extract(metadata, '$.folder_path') AS safari_folder,
       count(*) AS source_entries,
       sum(filter_category IS NOT NULL) AS filtered_entries
FROM occurrences
WHERE source LIKE '%/sources/safari/Bookmarks.html'
GROUP BY safari_folder;

SELECT DISTINCT l.title, l.canonical_url, l.idea_hook
FROM occurrences o JOIN links l ON l.id = o.link_id
WHERE json_extract(o.metadata, '$.folder_path') = 'Favorites / to export';
```

`--bank /absolute/path/idea_bank.sqlite3` selects another bank. Without `--enrich`, ingestion stays local and new or changed metadata remains pending. With `--enrich`, only pending links are classified. Repeating an unchanged source preserves observation counts and reuses classifications. Status/title changes refresh source metadata; better metadata invalidates its old classification.

The Chrome reader captures a stable in-memory inventory, follows `CURRENT` and `MANIFEST`, validates CRC32C, decompresses Snappy, applies WAL sequences and tombstones, and decodes direct `ReadingListLocal` records. It never opens the live LevelDB engine or writes its files. Unsupported formats fail visibly. A Chrome removal does not erase an already imported historical observation from the bank.

The canonicalizer removes tracking parameters and ordinary page anchors, normalizes known host aliases, and retains meaningful queries, route fragments, case, explicit nondefault ports and HTTP/HTTPS distinctions. It does not assert that two different URLs serve the same document. Search/authentication/transaction/browser/error/local/private-workspace pages are recorded by category and input hash. Documentation paths are retained. Rejected inputs do not retain raw URL values in the observation table.

After a canonicalizer update, run `--recanonicalize --refilter`. `--prune-unreferenced` removes only link rows left without source observations after a migration; source observations themselves remain. The current extraction preserves exact raw source files separately for audit.

## Query

```sh
/Users/walle/.pyenv/versions/3.12.7/bin/python3 \
  /opt/projects/out/reading-list-idea-bank-2026-12-12/ingest_links.py \
  --query 'agent AND memory'
```

```sql
SELECT l.canonical_url, l.title, l.idea_hook, l.evidence_basis, l.confidence
FROM links_fts JOIN links l ON l.id = links_fts.rowid
WHERE links_fts MATCH 'agent AND memory'
ORDER BY rank LIMIT 20;

SELECT canonical_url, title, tags, idea_hook
FROM links
WHERE keep_tier = 'gem' AND domain = 'design_craft';

SELECT l.canonical_url, l.title
FROM links l, json_each(l.tags) t
WHERE t.value = 'distributed_systems' AND l.keep_tier != 'noise';
```

`links` holds normalized URLs and annotations. `occurrences` preserves source path, source row, input hash, historical state and filter category. Reading List locators are hashed to avoid retaining credentials in rejected source URLs. `import_runs` and `canonical_merges` record processing history. `enrichment_batches` retains validated model answers, request hashes and token usage. `source_checks` identifies the small set of primary pages separately inspected for the digest.

`keep_tier`, `domain`, `format`, tags and hooks are model judgments, not verified descriptions of fetched pages. `evidence_basis` separates URL-only inference from saved metadata. `source_checked=1` means the primary source page was inspected; it does not mean the publisher's claims were independently replicated. The bank includes historical browsing-cache rows as well as saved tabs and Reading List entries; it does not establish reading, agreement, or personal commitments.

## Enrichment and failure records

The batch command reads `/opt/projects/secrets/muse_macos_api_key` at execution and calls `muse-ember-1.1` on the Meta API. It uses Standard mode, minimal reasoning, structured JSON, exact input-ID validation, bounded retries, six concurrent requests and a shared request pacer below 150 RPM. It sends only normalized URLs and saved title/snippet metadata, not browser cookies, history databases, credentials, screenshots or complete pages.

The initial batch uses the [free offer through December 15, 2026](https://research.meta.ai/blog/muse-ember-1-1). Subsequent API batches follow [Meta's published pricing](https://dev.meta.ai/docs/pricing-rate-limits). [Standard-mode terms](https://dev.meta.ai/legal/terms-of-service) exclude training on content but retain content as needed for service, legal, security and policy purposes; no fixed deletion interval is promised there. No zero-retention entitlement is assumed.

Errors persist in `~/.local/state/reading-list-idea-bank/failures.sqlite3`, with timestamps, CLI surface, operation, message, context and recurrence counts. URL values are redacted. Records are deduplicated and bounded to 2,000 fingerprints. No automatic agent wake is installed.

## Verification

```sh
cd /opt/projects/workstation/tools/idea_bank
/Users/walle/.pyenv/versions/3.12.7/bin/python3 -m unittest -v test_ingest_links.py
```

Fixtures exercise positive Reading List protobufs, WAL puts/deletes, obsolete-table exclusion, tombstones, CRC corruption, Snappy overlap, source metadata refresh, repeated imports, FTS maintenance, tracking removal, semantic query retention, documentation paths, port distinctions, nested Safari folders, ZIP member selection and history exclusion, HTML exports and pasted Safari tabs.
