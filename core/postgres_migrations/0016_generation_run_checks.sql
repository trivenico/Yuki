ALTER TABLE public.conversation_generation_runs
 ADD CONSTRAINT fk_generation_run_conversation FOREIGN KEY(conversation_id) REFERENCES public.conversations(conversation_id) ON DELETE CASCADE,
 ADD CONSTRAINT fk_generation_run_user_message FOREIGN KEY(user_message_id) REFERENCES public.conversation_messages(message_id) ON DELETE CASCADE,
 ADD CONSTRAINT ck_generation_run_status CHECK(status IN ('running','completed','interrupted','failed','cancelled'));