-- 0004: updated_at triggers.
--
-- Keeps updated_at honest on the mutable tables without application code.

create or replace function set_updated_at() returns trigger
language plpgsql as $$
begin
    new.updated_at := now();
    return new;
end
$$;

-- The trigger function runs as the invoking role, so the application roles
-- need execute on it.
grant execute on function set_updated_at() to admin, recruiter, agent_readonly;

do $$
declare t text;
begin
    foreach t in array array['companies', 'people', 'identities', 'searches'] loop
        execute format($f$
            drop trigger if exists trg_%1$s_updated on %1$I;
            create trigger trg_%1$s_updated before update on %1$I
            for each row execute function set_updated_at()
        $f$, t);
    end loop;
end
$$;