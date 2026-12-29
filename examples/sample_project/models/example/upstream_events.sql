-- Stand-in for an upstream feed: the newest loaded record is always 10
-- minutes old (computed at query time), so `dbt freshness` ages stay
-- deterministic on any machine and at any run time.
select
    current_timestamp - interval '10 minutes' as loaded_at
