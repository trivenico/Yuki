"""Regression tests for Yuki's natural, consistent conversational identity."""
import unittest

from companion.persona import DEFAULT_PERSONA, Persona
from core.conversation_service import ConversationService


class YukiPersonaTests(unittest.TestCase):
    def test_default_identity_is_yuki_with_a_warm_greeting(self):
        self.assertEqual(DEFAULT_PERSONA.name, "Yuki")
        self.assertIn("Hai!", DEFAULT_PERSONA.greeting)

    def test_guidance_encourages_natural_conversation_not_helpdesk_scripts(self):
        guidance = DEFAULT_PERSONA.system_guidance().lower()
        self.assertIn("familiar, thoughtful companion", guidance)
        self.assertIn("rather than a scripted help desk", guidance)
        self.assertIn("vary your phrasing", guidance)
        self.assertIn("for simple chat, answer simply", guidance)

    def test_persona_remains_honest_and_cannot_grant_authority(self):
        guidance = DEFAULT_PERSONA.system_guidance().lower()
        self.assertIn("do not claim human feelings", guidance)
        self.assertIn("never pretend to remember", guidance)
        self.assertIn("never claim to have executed an action", guidance)
        self.assertIn("never grants tools", guidance) if "never grants tools" in guidance else self.assertIn("never grants", guidance)

    def test_custom_persona_name_and_style_are_respected(self):
        persona = Persona(name="Yuki", style="Gentle, witty, and concise.")
        guidance = persona.system_guidance()
        self.assertIn("You are Yuki", guidance)
        self.assertIn("Gentle, witty, and concise.", guidance)


if __name__ == "__main__":
    unittest.main()
