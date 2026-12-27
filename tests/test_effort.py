"""How hard a small model finds a task, and the effort that follows."""

from unittest import mock

from notostack import effort
from notostack.adapters import AdapterError
from notostack.settings import save
from test_sorting import SortingSandbox


class EffortTests(SortingSandbox):
    def judge(self, answer):
        def ask(home, project, model, prompt):
            self.asked.append(prompt)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return effort.judge(self.home, self.repo, "Rename every parser", ask)

    def test_the_last_word_counts_and_without_an_answer_there_is_no_level(self):
        for answer, level in (("ROUTINE", "low"), ("Not HARD, it is **NORMAL**.", "medium"), ("HARD", "high"), ("?", None), (AdapterError("x"), None)):
            with self.subTest(answer=answer):
                self.assertEqual(self.judge(answer), level)
        self.assertIn("Rename every parser", self.asked[0])

    def test_nobody_is_asked_with_a_fixed_setting_or_without_a_model(self):
        with mock.patch("notostack.sorting.pick_model", return_value=None):
            self.assertIsNone(self.judge("HARD"))
        save(self.home, {"thinking": "low"})
        self.assertIsNone(self.judge("HARD"))
        self.assertEqual(self.asked, [])
