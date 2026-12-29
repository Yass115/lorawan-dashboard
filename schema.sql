-- TTN (LoRaWAN) -> Supabase
-- À coller dans Supabase : SQL Editor > New query > Run
-- AVANT : remplacer CHANGE_MOI_SECRET (plus bas) par une longue chaîne aléatoire.

create table if not exists public.uplinks (
  id           bigint generated always as identity primary key,
  received_at  timestamptz not null,
  device_id    text        not null,
  f_port       int,
  f_cnt        bigint,
  payload      jsonb       not null default '{}'::jsonb,  -- decoded_payload de TTN
  frm_payload  text,                                      -- trame brute en base64
  rssi         real,
  snr          real,
  gateway_id   text,
  sf           int,
  unique (device_id, received_at)                         -- évite les doublons
);

create index if not exists uplinks_time_idx on public.uplinks (received_at desc);

-- Personne ne lit ni n'écrit la table avec la clé publique.
alter table public.uplinks enable row level security;
revoke all on public.uplinks from anon, authenticated;
grant select on public.uplinks to service_role;           -- clé secrète (Streamlit)

-- Fonction appelée par le webhook TTN. Le paramètre json sans nom est voulu :
-- c'est ce qui permet de recevoir le JSON de TTN tel quel.
create or replace function public.ttn_uplink(json)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  msg jsonb := $1::jsonb;
  up  jsonb := msg -> 'uplink_message';
  gw  jsonb;
begin
  if coalesce(current_setting('request.headers', true)::json ->> 'x-ttn-secret', '')
     <> 'CHANGE_MOI_SECRET' then
    raise sqlstate 'PT401' using message = 'secret invalide';
  end if;

  if up is null then
    return;  -- autre type de message (join, ack...) : ignoré
  end if;

  -- Passerelle qui a reçu le signal le plus fort
  select g into gw
  from jsonb_array_elements(coalesce(up -> 'rx_metadata', '[]'::jsonb)) as g
  order by (g ->> 'rssi')::real desc nulls last
  limit 1;

  insert into public.uplinks
    (received_at, device_id, f_port, f_cnt, payload, frm_payload, rssi, snr, gateway_id, sf)
  values (
    coalesce(up ->> 'received_at', msg ->> 'received_at')::timestamptz,
    msg -> 'end_device_ids' ->> 'device_id',
    (up ->> 'f_port')::int,
    coalesce((up ->> 'f_cnt')::bigint, 0),                -- TTN omet les valeurs à 0
    coalesce(up -> 'decoded_payload', '{}'::jsonb),
    up ->> 'frm_payload',
    (gw ->> 'rssi')::real,
    (gw ->> 'snr')::real,
    gw -> 'gateway_ids' ->> 'gateway_id',
    (up #>> '{settings,data_rate,lora,spreading_factor}')::int
  )
  on conflict (device_id, received_at) do nothing;
end;
$$;

revoke all on function public.ttn_uplink(json) from public;
grant execute on function public.ttn_uplink(json) to anon;
