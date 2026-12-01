-- Wipe conversation history and self-registered callers, keeping the four seeded demo
-- accounts. Useful immediately before recording a walkthrough, so the operator console
-- shows only what happens on camera.
--   docker exec -i loopp-support-agent-db-1 psql -U postgres -d support < backend/scripts/reset_demo.sql
BEGIN;
DELETE FROM messages;
DELETE FROM turn_traces;
DELETE FROM conversations;
DELETE FROM tickets;
DELETE FROM customers WHERE source <> 'fixture';
-- Un-refund the seeded charges so the refund demo is repeatable.
UPDATE customers
   SET charges = (SELECT jsonb_agg(c - 'refunded' || '{"refunded": false}'::jsonb)
                    FROM jsonb_array_elements(charges) AS c)
 WHERE source = 'fixture' AND jsonb_array_length(charges) > 0;
COMMIT;
