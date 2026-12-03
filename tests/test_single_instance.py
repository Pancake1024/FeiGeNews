import unittest

from newsbot.single_instance import SingleInstance


class SingleInstanceTests(unittest.TestCase):
    def test_second_launch_signals_the_first(self) -> None:
        first = SingleInstance("FeiGeNewsUnitTest")
        second = SingleInstance("FeiGeNewsUnitTest")
        try:
            self.assertTrue(first.primary)
            self.assertFalse(second.primary)
            second.signal()
            self.assertTrue(first.was_requested())
            self.assertFalse(first.was_requested())
        finally:
            first.close()
            second.close()

    def test_name_is_free_after_close(self) -> None:
        first = SingleInstance("FeiGeNewsUnitTest")
        first.close()
        again = SingleInstance("FeiGeNewsUnitTest")
        try:
            self.assertTrue(again.primary)
        finally:
            again.close()


if __name__ == "__main__":
    unittest.main()
