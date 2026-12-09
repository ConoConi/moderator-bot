-- Модератор-бот MultiTool: схема Supabase (таблицы + права + инкремент предупреждений)
-- Выполнить один раз в Supabase SQL Editor. Идемпотентно.

-- users: известные пользователи Telegram
create table if not exists public.users (
  user_id   bigint primary key,
  username  text,
  full_name text
);

-- global_bans: глобальные баны
create table if not exists public.global_bans (
  user_id   bigint primary key,
  username  text,
  full_name text
);

-- warnings: счётчики предупреждений по чатам
create table if not exists public.warnings (
  chat_id bigint,
  user_id bigint,
  count   integer not null default 0,
  primary key (chat_id, user_id)
);

-- roles: уровни ролей по чатам
create table if not exists public.roles (
  chat_id bigint,
  user_id bigint,
  level   integer not null default 0,
  primary key (chat_id, user_id)
);

-- chat_settings: флаг surf_only по чату
create table if not exists public.chat_settings (
  chat_id    bigint primary key,
  surf_only  integer not null default 0
);

-- chat_locks: флаг locked (анти-рейдер) по чату
create table if not exists public.chat_locks (
  chat_id bigint primary key,
  locked  integer not null default 0
);

-- chat_flags: флаг hide_creator по чату
create table if not exists public.chat_flags (
  chat_id      bigint primary key,
  hide_creator integer not null default 0
);

-- Права доступа для ролей PostgREST (anon / authenticated / service_role)
grant select, insert, update, delete on public.users          to anon, authenticated, service_role;
grant select, insert, update, delete on public.global_bans    to anon, authenticated, service_role;
grant select, insert, update, delete on public.warnings       to anon, authenticated, service_role;
grant select, insert, update, delete on public.roles          to anon, authenticated, service_role;
grant select, insert, update, delete on public.chat_settings  to anon, authenticated, service_role;
grant select, insert, update, delete on public.chat_locks     to anon, authenticated, service_role;
grant select, insert, update, delete on public.chat_flags     to anon, authenticated, service_role;

-- RLS: открытый доступ для простоты (бота хватает прав и без строгих политик)
alter table public.users         enable row level security;
alter table public.global_bans   enable row level security;
alter table public.warnings      enable row level security;
alter table public.roles         enable row level security;
alter table public.chat_settings enable row level security;
alter table public.chat_locks    enable row level security;
alter table public.chat_flags    enable row level security;

drop policy if exists "all_users" on public.users;
drop policy if exists "all_global_bans" on public.global_bans;
drop policy if exists "all_warnings" on public.warnings;
drop policy if exists "all_roles" on public.roles;
drop policy if exists "all_chat_settings" on public.chat_settings;
drop policy if exists "all_chat_locks" on public.chat_locks;
drop policy if exists "all_chat_flags" on public.chat_flags;

create policy "all_users"       on public.users       for all using (true) with check (true);
create policy "all_global_bans" on public.global_bans for all using (true) with check (true);
create policy "all_warnings"    on public.warnings    for all using (true) with check (true);
create policy "all_roles"       on public.roles       for all using (true) with check (true);
create policy "all_chat_settings" on public.chat_settings for all using (true) with check (true);
create policy "all_chat_locks"  on public.chat_locks  for all using (true) with check (true);
create policy "all_chat_flags"  on public.chat_flags  for all using (true) with check (true);