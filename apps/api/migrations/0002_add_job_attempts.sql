alter table jobs
    add column started_at timestamptz,
    add column attempts integer not null default 0;
