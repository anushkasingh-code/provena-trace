create table jobs (
    id           uuid primary key default gen_random_uuid(),
    claim_text   text not null,
    status       text not null default 'queued'
                 check (status in ('queued', 'running', 'completed', 'failed')),
    verdict      text
                 check (verdict in ('SUPPORTED', 'REFUTED', 'DISPUTED', 'INSUFFICIENT')),
    verdict_rule text,
    created_at   timestamptz not null default now()
);

create index jobs_status_created_idx on jobs (status, created_at);

create table events (
    job_id     uuid not null references jobs (id) on delete cascade,
    seq        integer not null,
    type       text not null,
    payload    jsonb not null default '{}',
    created_at timestamptz not null default now(),
    primary key (job_id, seq)
);