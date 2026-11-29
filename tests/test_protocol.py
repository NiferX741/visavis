import unittest

from visavis.protocol import CODE_ALPHABET, codes_match, generate_code, normalize_code


class ProtocolTest(unittest.TestCase):
    def test_code_alphabet_avoids_ambiguous_glyphs(self):
        for char in "0O1I":
            self.assertNotIn(char, CODE_ALPHABET)

    def test_generated_code_matches_itself_with_spaces(self):
        code = generate_code()
        self.assertEqual(len(code), 6)
        self.assertTrue(set(code) <= set(CODE_ALPHABET))
        messy = f" {code[:3].lower()} {code[3:]} "
        self.assertTrue(codes_match(messy, code))
        self.assertFalse(codes_match("ZZZZZZ", code))

    def test_normalize_drops_separators(self):
        self.assertEqual(normalize_code("ab-c 12"), "ABC12")


if __name__ == "__main__":
    unittest.main()
