import unittest

import loose_interviews


class LooseInterviewsTest(unittest.TestCase):
    def test_normalizes_english_first_block_without_translation(self) -> None:
        lines = [
            "Steve Chen",
            "Associate Executive Director",
            "Tzu Chi USA Greater Washington D.C. Region",
            "慈濟美國華府分會副執行長 陳思齊",
            "這是我們的食物發放活動",
            "我們從疫情期間就開始了",
        ]

        result = loose_interviews.normalize(lines)

        self.assertTrue(result.detected)
        self.assertEqual(
            result.lines,
            [
                "(Steve Chen)",
                "/*SUPER:",
                "慈濟美國華府分會副執行長｜陳思齊//",
                "這是我們的食物發放活動//",
                "我們從疫情期間就開始了//",
                "*/",
            ],
        )

    def test_normalizes_chinese_first_block_and_detached_translation(self) -> None:
        lines = [
            "華府慈濟人文學校教師 陳宜君",
            "Julie Chen",
            "Teacher",
            "Tzu Chi Academy, Washington DC",
            "今年是我第四年",
            "在慈濟人文學校教書",
            "",
            "This is my fourth year",
            "teaching at Tzu Chi Academy.",
        ]

        result = loose_interviews.normalize(lines)

        self.assertEqual(
            result.lines,
            [
                "(Julie Chen)",
                "/*SUPER:",
                "華府慈濟人文學校教師｜陳宜君//",
                "今年是我第四年//",
                "在慈濟人文學校教書//",
                "*/",
                "This is my fourth year",
                "teaching at Tzu Chi Academy.",
            ],
        )

    def test_keeps_ns_inside_the_current_speaker_block(self) -> None:
        lines = [
            "華府慈濟人文學校學生 楊元盛",
            "Aidan Yang",
            "Student",
            "我來這裡上課",
            "NS",
            "接下來是國畫",
            "Next is traditional Chinese painting.",
            "華府慈濟人文學校教師 陳宜君",
            "Julie Chen",
            "Teacher",
            "今年是我第四年",
        ]

        result = loose_interviews.normalize(lines)

        self.assertEqual(result.lines.count("/*SUPER:"), 2)
        self.assertIn("NS", result.lines)
        ns_index = result.lines.index("NS")
        self.assertEqual(
            result.lines[ns_index : ns_index + 3],
            ["NS", "接下來是國畫//", "*/"],
        )

    def test_accepts_chinese_label_without_space_before_name(self) -> None:
        result = loose_interviews.normalize(
            [
                "華府慈濟人文學校校長劉必威",
                "Pick Wei Lau",
                "Principal",
                "我們有100名學生",
            ]
        )

        self.assertEqual(result.lines[2], "華府慈濟人文學校校長｜劉必威//")

    def test_accepts_chinese_name_then_role_after_english_header(self) -> None:
        result = loose_interviews.normalize(
            [
                "Josefina Maria Alvarado",
                "Care Recipient",
                "荷西菲娜·瑪麗亞·阿爾瓦拉多",
                "慈濟照顧戶",
                "我來自薩爾瓦多",
            ]
        )

        self.assertEqual(result.lines[2], "慈濟照顧戶｜荷西菲娜·瑪麗亞·阿爾瓦拉多//")

    def test_preserves_report_credits_after_last_interview(self) -> None:
        lines = [
            "Senia Esmeralda Lara",
            "Care Recipient",
            "慈濟照顧戶 塞妮亞·埃斯梅拉達·拉拉",
            "他們真的很棒",
            "They're wonderful.",
            "美國報導//",
            "飛睿丹 龍翔宇 拉費拉",
            "*/",
        ]

        result = loose_interviews.normalize(lines)

        close = result.lines.index("*/")
        self.assertEqual(result.lines[close + 1], "They're wonderful.")
        self.assertEqual(
            result.lines[close + 2 :],
            ["美國報導//", "飛睿丹 龍翔宇 拉費拉", "*/"],
        )

    def test_recognizes_unlisted_title_and_keeps_ns_continuation(self) -> None:
        label = "首都地區食物銀行北維吉尼亞州地區資深總監 凱莉·安德里亞"
        lines = [
            "Kelly Andreae",
            "Senior Director, Northern Virginia Region",
            "Capital Area Food Bank",
            label,
            "首都地區食物銀行是慈善食物援助體系的支柱",
            "Capital Area Food Bank is the backbone of the charitable food system",
            "(NS)",
            "我很喜歡這一段",
            "I love this part",
            label,
            "慈濟是我們非常棒的合作夥伴之一",
            "Buddhist Tzu Chi is one of our amazing partners",
        ]

        result = loose_interviews.normalize(lines)

        self.assertEqual(result.lines.count("/*SUPER:"), 1)
        self.assertEqual(
            result.lines[2],
            "首都地區食物銀行北維吉尼亞州地區資深總監｜凱莉·安德里亞//",
        )
        ns = result.lines.index("(NS)")
        self.assertEqual(
            result.lines[ns : ns + 3],
            ["(NS)", "我很喜歡這一段//", "慈濟是我們非常棒的合作夥伴之一//"],
        )
        self.assertEqual(result.lines.count(label), 0)

    def test_does_not_touch_standard_or_ambiguous_text(self) -> None:
        standard = ["/*SUPER:", "教師｜陳宜君//", "大家好", "*/"]
        ambiguous = ["這是一般旁白", "This is ordinary narration."]

        self.assertEqual(loose_interviews.normalize(standard).lines, standard)
        self.assertFalse(loose_interviews.normalize(standard).detected)
        self.assertEqual(loose_interviews.normalize(ambiguous).lines, ambiguous)
        self.assertFalse(loose_interviews.normalize(ambiguous).detected)


if __name__ == "__main__":
    unittest.main()
