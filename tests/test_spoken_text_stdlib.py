"""Heading lines and web links are never narrated; story wording is otherwise unchanged."""
import unittest

from byron_video.spoken_text import prepare_story


class SpokenTextChecks(unittest.TestCase):
    def test_live_story_header_is_set_aside(self):
        # The shape of the real trial paste: title, byline, bare site name, then the story.
        script = ('The Woman Who Waited\n\nby Lord Byron\n\nbadmaddangerous.com\n\n'
                  'At thirty-six, Leila Mehra was considered the most beautiful woman in Bombay.\n\nShe was married twice.')
        text, skipped = prepare_story(script)
        self.assertTrue(text.startswith('At thirty-six, Leila Mehra'))
        self.assertEqual(skipped, {'heading': ['The Woman Who Waited', 'by Lord Byron'], 'links': 1})

    def test_title_and_links_are_set_aside(self):
        script = ('The Old Couple on the Bench\n\nThey sat down slowly. The park was quiet.\n\n'
                  'Read more: https://badmaddangerous.com/old-couple\n\nShe smiled at him, see www.example.com/x for more.')
        text, skipped = prepare_story(script)
        self.assertEqual(text, 'They sat down slowly. The park was quiet.\n\nShe smiled at him, see  for more.')
        self.assertEqual(skipped, {'heading': ['The Old Couple on the Bench'], 'links': 2})

    def test_plain_domain_inside_a_sentence_is_story_wording(self):
        text, skipped = prepare_story('She ordered the frame from Amazon.com and waited.')
        self.assertEqual(text, 'She ordered the frame from Amazon.com and waited.'); self.assertEqual(skipped['links'], 0)

    def test_markdown_link_keeps_label_and_heading_title(self):
        text, skipped = prepare_story('# A Title, With Comma\nThey met at [the gallery](https://example.com/g).')
        self.assertEqual(text, 'They met at the gallery.'); self.assertEqual(skipped['heading'], ['A Title, With Comma'])

    def test_story_without_heading_is_unchanged(self):
        story = 'They sat down slowly.\nThe park was quiet.\n\n\n\nShe smiled.'
        text, skipped = prepare_story(story)
        self.assertEqual(text, 'They sat down slowly.\nThe park was quiet.\n\nShe smiled.')
        self.assertEqual(skipped, {'heading': [], 'links': 0})
        self.assertEqual(prepare_story('One short opening line\nstill the story.')[1]['heading'], [])  # No blank line after.

    def test_title_directly_above_its_byline_is_the_title(self):
        # Pasted from an email: no blank line between the title and "by Lord Byron".
        text, skipped = prepare_story('A Grief of Her Own\nby Lord Byron\n\nSignora Teresa wept.\n\nThere was never a card.')
        self.assertEqual(skipped['heading'], ['A Grief of Her Own', 'by Lord Byron'])
        self.assertTrue(text.startswith('Signora Teresa wept.'))

    def test_bold_title_from_email_loses_its_asterisks(self):
        text, skipped = prepare_story('*A Grief of Her Own*\n*by Lord Byron*\n\nSignora Teresa wept.')
        self.assertEqual(skipped['heading'], ['A Grief of Her Own', 'by Lord Byron'])
        self.assertEqual(text, 'Signora Teresa wept.')

    def test_title_with_the_story_straight_beneath_it(self):
        text, skipped = prepare_story('A Grief of Her Own\nSignora Teresa wept.\n\nThere was never a card.')
        self.assertEqual(skipped['heading'], ['A Grief of Her Own'])
        self.assertTrue(text.startswith('Signora Teresa wept.'))
        self.assertEqual(prepare_story('The weight of wings\n“Come,” she said.')[1]['heading'], ['The weight of wings'])

    def test_a_wrapped_first_line_is_story_not_title(self):
        # Plain-text email wraps long lines; the next line carries on in lower case.
        text, skipped = prepare_story('Signora Teresa Esposito had attended nearly two thousand funerals in Naples\nand had been sorry at eleven.')
        self.assertEqual(skipped['heading'], [])
        self.assertTrue(text.startswith('Signora Teresa Esposito'))

    def test_nothing_left_is_refused(self):
        with self.assertRaises(ValueError): prepare_story('Just A Title\n\nhttps://example.com')


if __name__ == '__main__': unittest.main()


class SeriesTitleLine(unittest.TestCase):
    def test_series_and_title_on_one_line_split_into_card_and_spoken_title(self):
        from byron_video.spoken_text import prepare_story, split_series_title
        script = 'Wicked Little Tales: Aren’t You Dead?\n\nThe first time Beatrice saw her, she laughed.\nShe never stopped.'
        narrated, skipped = prepare_story(script)
        self.assertEqual(skipped['heading'], ['Wicked Little Tales'])
        self.assertTrue(narrated.startswith('Aren’t You Dead?\n\nThe first time Beatrice'))
        self.assertEqual(prepare_story('*Wicked Little Tales: The Last Waltz*\nShe danced.')[1]['heading'], ['Wicked Little Tales'])

    def test_ordinary_openings_are_left_alone(self):
        from byron_video.spoken_text import split_series_title
        for script in ('Note: this story is true.\nIt happened.', 'He said: Come here now.\nShe did.',
                       'Wicked Little Tales: Aren’t You Dead?', 'the tales: Aren’t You Dead?\nStory.',
                       'Wicked Little Tales\n\nAren’t You Dead?\n\nStory.'):
            with self.subTest(script=script[:20]):
                self.assertEqual(split_series_title(script), script)


class SecondTitleLine(unittest.TestCase):
    def test_series_then_story_title_on_separate_lines(self):
        from byron_video.spoken_text import prepare_story
        narrated, skipped = prepare_story('Wicked Little Tales\n\nThe Villa at Serafina\n\nThe first time she came, she laughed.\nMore.')
        self.assertEqual((skipped['heading'], skipped['title']), (['Wicked Little Tales'], 'The Villa at Serafina'))
        self.assertTrue(narrated.startswith('The Villa at Serafina\n\nThe first time'))  # Read aloud, as typed.

    def test_title_with_a_byline_is_unchanged(self):
        from byron_video.spoken_text import prepare_story
        narrated, skipped = prepare_story('The Prisoner of Chillon\nby Lord Byron\n\nMy hair is grey.\nMore.')
        self.assertEqual(skipped, {'heading': ['The Prisoner of Chillon', 'by Lord Byron'], 'links': 0})
