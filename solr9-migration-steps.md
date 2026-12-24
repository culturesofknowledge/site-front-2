# Upgrading a server from Solr 6.2 to Solr 9.10.1

This release also adds accent-insensitive search and surname-first browse ordering.
All three need a full reindex. Run it once, after the upgrade.

**Expect downtime:** the site has no search data from step 2 until the reindex in step 6 finishes
(about 40 minutes on a developer laptop; the indexer README allows for a few hours).

## Before you start
- Have the current CSV export ready in `CSV_FOLDER_IMPORT_PATH`.
- Note the branch or commit the server is on now, for rollback.
- Record the current record counts, to compare afterwards:
  `curl "http://localhost:8983/solr/<core>/select?q=*:*&rows=0"` for
  `all people locations institutions works manifestations images comments resources`.
- Check free disk space: the old data is kept alongside the new.

## Steps
Run from the repository root.

1. Stop the services.
   ```
   docker compose stop web solr indexer
   ```
2. Move the old indexes aside. Solr 9 cannot open them. Do not delete them.
   ```
   mv docker-emlo/solr-data docker-emlo/solr-data-solr6
   mkdir docker-emlo/solr-data
   ```
3. Get the new code. Indexing rewrites `core.properties`, so restore those files first.
   ```
   git checkout -- 'docker-emlo/solr-conf/solr/home/*/core.properties'
   git pull        # or check out the release branch
   ```
4. Let Solr write to its folders. Solr 9 runs as user `solr` (uid 8983), not as root.
   ```
   sudo chmod -R a+rwX docker-emlo/solr-data docker-emlo/solr-conf/solr/home
   ```
5. Rebuild the Solr image and start it. Without `build`, the old 6.2 image is reused.
   ```
   docker compose build solr
   docker compose up -d solr redis
   curl "http://localhost:8983/solr/admin/cores?action=STATUS&wt=json"
   ```
   Expect 18 cores and an empty `initFailures`.
6. Reindex (see `indexer/README.md`). The indexer clears its Redis databases.
   ```
   echo -n 1 > "$CSV_FOLDER_IMPORT_PATH/need_index"
   docker compose up -d indexer
   docker compose logs -f indexer
   ```
   It is finished when `need_index` contains `0`.
   "Problem with relationship" lines in the log are known and do not come from Solr.
7. Start the site.
   ```
   docker compose up -d web
   ```

## Check after the upgrade
- Record counts match the ones taken before (for the same CSV export).
- Browse people, letter K: "Ka, ..." is listed before "Kaas, ...". Check places and repositories too.
- Search a name with and without its accent: the counts are the same.
- Search, advanced search and a profile page of each type load.

## Changes users will notice
- Accented and unaccented spellings now match each other, so some result counts go up.
- Names starting with an accented letter are now listed under the base letter.

## Rollback
```
docker compose stop web solr indexer
mv docker-emlo/solr-data docker-emlo/solr-data-solr9
mv docker-emlo/solr-data-solr6 docker-emlo/solr-data
git checkout -- 'docker-emlo/solr-conf/solr/home/*/core.properties'
git checkout <previous branch or commit>
docker compose build solr
docker compose up -d solr redis web
```

## If the HTML indexing fix is released at the same time
The `all`, `all_stage`, `works` and `works_stage` schemas need the `dcterms_abstract_html` field
(included on the `bug_fix/indexing_html` branch). Without it the reindex fails on the first batch.
