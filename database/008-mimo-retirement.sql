-- Retirement of the Mimo Driver (DRV-7.6). Applied only by migrate_schema.py,
-- and only with the owner's confirmation of the rows that this revision's
-- `deletes` query in migrations.toml counts (DRV-7.7).
--
-- Deleted (DRV-D56): the records of the MiMo subscription, and the import
-- records of MiMo sessions with the archived chats those imports created.
-- A chat held in Arbol through the Mimo Driver keeps every row: its Exchanges
-- and its saved settings stay as written.
DO $mimo$
DECLARE
  imported uuid[];
BEGIN
  SELECT coalesce(array_agg(chat_id), '{}'::uuid[]) INTO imported
  FROM public.chat_imports
  WHERE tool = 'mimo';

  DELETE FROM public.exchange_imports WHERE chat_id = ANY (imported);
  DELETE FROM public.exchange_phase_details d USING public.exchanges e
    WHERE d.exchange_id = e.id AND e.chat_id = ANY (imported);
  DELETE FROM public.exchange_notes n USING public.exchanges e
    WHERE n.exchange_id = e.id AND e.chat_id = ANY (imported);
  DELETE FROM public.runs r USING public.exchanges e
    WHERE r.exchange_id = e.id AND e.chat_id = ANY (imported);
  DELETE FROM public.tool_calls t USING public.exchanges e
    WHERE t.exchange_id = e.id AND e.chat_id = ANY (imported);
  DELETE FROM public.messages m USING public.exchanges e
    WHERE m.exchange_id = e.id AND e.chat_id = ANY (imported);
  -- An Exchange may name the Exchange that replaced it in the same chat.
  UPDATE public.exchanges SET replaced_by = NULL
    WHERE chat_id = ANY (imported) AND replaced_by IS NOT NULL;
  DELETE FROM public.exchanges WHERE chat_id = ANY (imported);
  DELETE FROM public.drafts WHERE chat_id = ANY (imported);
  DELETE FROM public.chat_settings WHERE chat_id = ANY (imported);
  DELETE FROM public.chat_marks WHERE chat_id = ANY (imported);
  DELETE FROM public.chat_imports WHERE tool = 'mimo';
  DELETE FROM public.chats WHERE id = ANY (imported);

  DELETE FROM public.vigor_results WHERE driver = 'mimo';
  DELETE FROM public.vigor_reports WHERE driver = 'mimo';
  DELETE FROM public.seqoya_subscription_proofs WHERE driver = 'mimo';
  DELETE FROM public.seqoya_browser_bindings WHERE driver = 'mimo';
  DELETE FROM public.seqoya_subscriptions WHERE driver = 'mimo';
END
$mimo$;

ALTER TABLE public.seqoya_subscription_proofs
  DROP CONSTRAINT seqoya_subscription_proofs_driver_check,
  ADD CONSTRAINT seqoya_subscription_proofs_driver_check
    CHECK (driver IN ('codex', 'claude', 'pi'));

ALTER TABLE public.chat_imports
  DROP CONSTRAINT chat_imports_tool_check,
  ADD CONSTRAINT chat_imports_tool_check
    CHECK (tool IN ('claude-code', 'codex', 'kimi-code', 'pi'));
