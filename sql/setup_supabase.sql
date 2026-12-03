-- Deal-Prep Copilot: Supabase pgvector setup.
-- Run once in the Supabase SQL Editor. Safe to re-run.

-- 1. Extension
create extension if not exists vector;

-- 2. Documents table (one row per Markdown chunk)
create table if not exists public.documents (
    id              text primary key,              -- sha256(source_file || '::' || chunk_index)
    source_file     text not null,
    doc_type        text not null default 'general',
    section_header  text not null default '',
    content         text not null,
    metadata        jsonb not null default '{}'::jsonb,
    embedding       vector(1536) not null,         -- text-embedding-3-small
    ingested_at     timestamptz not null default now()
);

-- Named constraint, dropped + re-added so re-running this script updates the allowed types.
alter table public.documents drop constraint if exists documents_doc_type_check;
alter table public.documents add constraint documents_doc_type_check
    check (doc_type in ('pricing', 'battlecard', 'proposal', 'case_study',
                        'playbook', 'product_spec', 'general'));

create index if not exists documents_source_file_idx on public.documents (source_file);
create index if not exists documents_doc_type_idx on public.documents (doc_type);

-- 3. Approximate nearest-neighbour index (cosine distance)
create index if not exists documents_embedding_hnsw_idx
    on public.documents using hnsw (embedding vector_cosine_ops);

-- 4. Row Level Security: anon (publishable key) may only read. service_role (secret key) bypasses RLS for ingest writes.
alter table public.documents enable row level security;

drop policy if exists "documents_anon_read_only" on public.documents;
create policy "documents_anon_read_only"
    on public.documents
    for select
    to anon
    using (true);

revoke insert, update, delete, truncate on public.documents from anon, authenticated;
grant select on public.documents to anon;

-- 5. Similarity search RPC (similarity = 1 - cosine distance)
create or replace function public.match_documents(
    query_embedding  vector(1536),
    match_threshold  float default 0.45,
    match_count      int   default 8,
    filter_doc_type  text  default null
)
returns table (
    id             text,
    source_file    text,
    doc_type       text,
    section_header text,
    content        text,
    metadata       jsonb,
    similarity     float
)
language sql
stable
security invoker
set search_path = public, extensions
as $$
    select
        d.id,
        d.source_file,
        d.doc_type,
        d.section_header,
        d.content,
        d.metadata,
        1 - (d.embedding <=> query_embedding) as similarity
    from public.documents d
    where (filter_doc_type is null or d.doc_type = filter_doc_type)
      and 1 - (d.embedding <=> query_embedding) >= match_threshold
    order by d.embedding <=> query_embedding
    limit least(greatest(match_count, 1), 50);
$$;

revoke all on function public.match_documents(vector, float, int, text) from public;
grant execute on function public.match_documents(vector, float, int, text) to anon, service_role;
