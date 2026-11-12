"""Bảng thử nghiệm 16 ca (T01–T16) và edge case trong tài liệu thuật toán ĐRL."""
import json
import unittest

import drl_algo as drl

FULL_EVIDENCE = list(drl.REQUIRED_EVIDENCE)
WINDOW = {'window_start': '2024-09-16', 'window_end': '2025-02-23'}


def profile(scores, rule_set='HCMUS_2020_QD1028', **extra):
    base = {'student_id': '23120001', 'rule_set': rule_set,
            'scores': {str(i + 1): value for i, value in enumerate(scores)}, 'penalty': 0,
            'counted_once': [], 'counted_activity_ids': [], 'best_points': {},
            'discipline': 'none', 'on_leave': False, **WINDOW}
    base.update(extra)
    return base


def activity(criterion_id, act_id='A1', date='2024-11-20', **extra):
    base = {'id': act_id, 'name': 'Hoạt động ' + criterion_id, 'criterion_id': criterion_id, 'date': date,
            'attrs': {}, 'evidence': FULL_EVIDENCE, 'activity_type': 'normal'}
    base.update(extra)
    return base


BASE = [20, 15, 10, 20, 5]           # = 70
DRAFT = [12, 20, 16, 10, 10]          # = 68


class SixteenCaseTable(unittest.TestCase):
    """Mỗi ca so đúng: thực nhận, tổng mới, nhãn và nguyên nhân như bảng trong PDF."""

    def check(self, result, awarded, total, label, cap_type=()):
        self.assertEqual(result['awarded'], awarded, result['reason'])
        self.assertEqual(result['new_total'], total, result['reason'])
        self.assertEqual(result['label'], label, result['reason'])
        self.assertEqual(result['cap_type'], list(cap_type))
        self.assertTrue(result['reason'])

    def test_T01_muc_4_only_has_5_points_left(self):
        r = drl.estimate(activity('4.2'), profile(BASE))
        self.check(r, 5, 75, 'Tràn trần', ['muc'])
        self.assertIn('Thực nhận 5 trên 10 điểm vì mục 4 chỉ còn 5/25 điểm trống', r['reason'])
        self.assertEqual(r['new_scores'][4], 25)

    def test_T02_room_in_muc_and_total(self):
        r = drl.estimate(activity('1.6'), profile(BASE))
        self.check(r, 5, 75, 'Cộng đủ')
        self.assertEqual(r['reason'], 'Cộng đủ 5 điểm vào mục 1.')

    def test_T03_muc_4_full(self):
        r = drl.estimate(activity('4.3', attrs={'duration_hours': 40}), profile([20, 15, 10, 25, 5]))
        self.check(r, 0, 75, 'Tràn trần', ['muc'])
        self.assertEqual(r['points'], 10)
        self.assertIn('mục 4 đã đầy (25/25)', r['reason'])

    def test_T04_volunteer_ladder_under_24_hours(self):
        r = drl.estimate(activity('4.3', attrs={'duration_hours': 10}), profile(BASE))
        self.check(r, 5, 75, 'Cộng đủ')

    def test_T05_total_about_to_reach_100(self):
        r = drl.estimate(activity('3.3'), profile([25, 20, 15, 20, 17]))
        self.check(r, 3, 100, 'Tràn trần', ['tong'])
        self.assertIn('tổng ĐRL chỉ còn 3 điểm để đạt trần 100', r['reason'])
        self.assertIsNone(r['suggestion'])  # Tổng đã đủ 100 thì không cần gợi ý.

    def test_T06_international_paper(self):
        self.check(drl.estimate(activity('5.4'), profile(BASE)), 25, 95, 'Cộng đủ')

    def test_T07_missing_confirmer(self):
        evidence = [item for item in FULL_EVIDENCE if item != 'confirmer']
        r = drl.estimate(activity('3.5', evidence=evidence), profile(BASE))
        self.check(r, 0, 70, 'Chưa đủ căn cứ')
        self.assertEqual(r['reason'], 'Minh chứng thiếu thông tin tối thiểu: đơn vị xác nhận.')

    def test_T08_outside_evaluation_window(self):
        r = drl.estimate(activity('4.2', date='2025-03-10'), profile(BASE))
        self.check(r, 0, 70, 'Chưa đủ căn cứ')
        self.assertEqual(r['reason'], 'Hoạt động ngày 10/03/2025 nằm ngoài thời gian đánh giá (16/09/2024–23/02/2025).')

    def test_T09_once_per_semester_criterion_already_used(self):
        r = drl.estimate(activity('4.1'), profile(BASE, counted_once=['4.1']))
        self.check(r, 0, 70, 'Tràn trần', ['tieu_chi'])
        self.assertIn('chỉ tính một lần mỗi học kỳ và đã được tính', r['reason'])

    def test_T10_activity_already_counted(self):
        r = drl.estimate(activity('4.2', act_id='HM-01'), profile(BASE, counted_activity_ids=['HM-01']))
        self.check(r, 0, 70, 'Chưa đủ căn cứ')
        self.assertIn('đã được ghi nhận trước đó', r['reason'])

    def test_T11_first_prize_after_third_prize_same_contest(self):
        act = activity('5.2', attrs={'result': 'nhat'}, achievement_key='olympic-tin-2024')
        r = drl.estimate(act, profile(BASE, best_points={'olympic-tin-2024': 3}))
        self.check(r, 2, 72, 'Cộng đủ')
        self.assertEqual(r['points'], 5)
        self.assertIn('chỉ cộng phần chênh lệch so với mức 3 đã tính', r['reason'])

    def test_T12_penalty_not_capped_by_muc(self):
        r = drl.estimate(activity('6.2'), profile(BASE))
        self.check(r, -15, 55, 'Trừ điểm')
        self.assertEqual(r['new_penalty'], -15)
        self.assertIn('điểm trừ không bị giới hạn trần mục', r['reason'])

    def test_T13_suspended_student_is_not_evaluated(self):
        r = drl.estimate(activity('4.2'), profile(BASE, discipline='dinh_chi'))
        self.assertEqual((r['awarded'], r['new_total'], r['label'], r['grade']), (0, None, 'Chưa đủ căn cứ', None))

    def test_T14_reprimand_caps_grade_at_kha(self):
        r = drl.estimate(activity('3.5'), profile([25, 18, 15, 17, 8], discipline='khien_trach'))
        self.check(r, 5, 88, 'Cộng đủ')
        self.assertEqual(r['grade'], 'Khá')
        self.assertIn('Xếp loại theo điểm là Tốt nhưng đang bị kỷ luật', r['reason'])

    def test_T15_draft_rule_set_muc_3_has_4_left(self):
        r = drl.estimate(activity('3.b', points=8), profile(DRAFT, rule_set='HCMUS_DRAFT_2026'))
        self.check(r, 4, 72, 'Tràn trần', ['muc'])
        self.assertIn('mục 3 chỉ còn 4/20 điểm trống', r['reason'])

    def test_T16_draft_rule_set_without_published_points(self):
        r = drl.estimate(activity('4.a'), profile(DRAFT, rule_set='HCMUS_DRAFT_2026'))
        self.check(r, 0, 68, 'Chưa đủ căn cứ')
        self.assertIn('chưa có bảng điểm chi tiết và hoạt động chưa công bố điểm', r['reason'])

    def test_all_required_labels_are_covered(self):
        self.assertEqual(set(drl.LABELS), {'Cộng đủ', 'Tràn trần', 'Chưa đủ căn cứ', 'Trừ điểm'})


class EdgeCases(unittest.TestCase):
    def test_score_above_cap_is_clamped_first(self):
        r = drl.estimate(activity('4.2'), profile([20, 15, 10, 30, 5]))
        self.assertEqual((r['awarded'], r['label'], r['cap_type'], r['total_before']), (0, 'Tràn trần', ['muc'], 75))

    def test_apply_result_then_once_criterion_is_capped(self):
        prof = profile(BASE)
        act = activity('4.1')
        first = drl.estimate(act, prof)
        self.assertEqual(first['label'], 'Tràn trần')  # mục 4 chỉ còn 5 điểm
        after = drl.apply_result(prof, act, first)
        self.assertIn('4.1', after['counted_once'])
        self.assertIn('A1', after['counted_activity_ids'])
        again = drl.estimate(activity('4.1', act_id='A2'), after)
        self.assertEqual((again['label'], again['cap_type']), ('Tràn trần', ['tieu_chi']))

    def test_penalty_never_drops_total_below_zero(self):
        r = drl.estimate(activity('6.2'), profile([10, 0, 0, 0, 0]))
        self.assertEqual((r['awarded'], r['new_total']), (-10, 0))
        self.assertIn('chỉ giảm 10 điểm', r['reason'])

    def test_unknown_criterion_and_missing_ladder_attribute(self):
        self.assertIn('9.9', drl.estimate(activity('9.9'), profile(BASE))['reason'])
        r = drl.estimate(activity('4.3'), profile(BASE))
        self.assertEqual(r['label'], 'Chưa đủ căn cứ')
        self.assertIn('thiếu hoặc sai thuộc tính', r['reason'])

    def test_temporary_leave_is_fixed_at_50(self):
        r = drl.estimate(activity('4.2'), profile(BASE, on_leave=True))
        self.assertEqual((r['new_total'], r['label'], r['grade']), (50, 'Chưa đủ căn cứ', 'Trung bình'))

    def test_warning_caps_grade_at_trung_binh(self):
        r = drl.estimate(activity('1.6'), profile([25, 20, 25, 17, 0], discipline='canh_cao'))
        self.assertEqual((r['new_total'], r['grade']), (92, 'Trung bình'))

    def test_draft_rejects_fundraising_but_2020_keeps_criterion_4_5(self):
        draft = drl.estimate(activity('4.a', points=3, activity_type='fundraising'), profile(DRAFT, rule_set='HCMUS_DRAFT_2026'))
        self.assertEqual(draft['label'], 'Chưa đủ căn cứ')
        self.assertIn('quyên góp', draft['reason'])
        self.assertEqual(drl.estimate(activity('4.5', activity_type='fundraising'), profile(BASE))['awarded'], 3)

    def test_ladders_tables_and_level_merge(self):
        cases = [('1.2', {'gpa': 8.0}, 10), ('1.2', {'gpa': 10.0}, 15), ('1.2', {'gpa': 4.9}, None),
                 ('1.4', {'gpa_delta': 0.85}, 10), ('4.3', {'duration_hours': 24}, 10),
                 ('4.3', {'duration_hours': 168}, 15), ('3.1', {'level': 'quoc_gia'}, 10),
                 ('3.14', {'role': 'ctv', 'level': 'khoa'}, 3), ('3.14', {'role': 'ctv', 'level': 'lop'}, None),
                 ('4.4', {'role': 'btc', 'level': 'dhqg'}, 10), ('1.7', {'role': 'ctv'}, 5),
                 ('5.1', {'form': 'hc_quoc_gia'}, 15), ('6.4', {'status': 'khong_dat'}, -10)]
        for crit_id, attrs, expected in cases:
            with self.subTest(crit_id=crit_id, attrs=attrs):
                crit = drl.find_criterion(drl.RULESETS['HCMUS_2020_QD1028'], crit_id)
                self.assertEqual(drl.lookup_points(crit, drl.normalize_activity(activity(crit_id, attrs=attrs))), expected)

    def test_best_only_same_or_lower_level_is_capped_by_criterion(self):
        act = activity('5.2', attrs={'result': 'ba'}, achievement_key='k')
        r = drl.estimate(act, profile(BASE, best_points={'k': 5}))
        self.assertEqual((r['awarded'], r['label'], r['cap_type']), (0, 'Tràn trần', ['tieu_chi']))

    def test_suggestion_points_to_muc_with_most_room(self):
        r = drl.estimate(activity('4.2'), profile(BASE))
        self.assertEqual(r['suggestion'], {'muc': 5, 'room': 25})
        self.assertIn('Gợi ý: mục 5 còn 25 điểm trống', r['reason'])

    def test_planning_mode_skips_missing_evidence_but_lists_it(self):
        act = activity('4.2', evidence=[])
        self.assertEqual(drl.estimate(act, profile(BASE))['label'], 'Chưa đủ căn cứ')
        r = drl.estimate(act, profile(BASE), planning=True)
        self.assertEqual(r['awarded'], 5)
        self.assertTrue(any('đơn vị xác nhận' in note for note in r['notes']))

    def test_no_window_skips_date_check_with_note(self):
        prof = profile(BASE, window_start=None, window_end=None)
        r = drl.estimate(activity('4.2', date=None), prof)
        self.assertEqual(r['awarded'], 5)
        self.assertTrue(r['notes'])

    def test_activity_without_date_when_window_set(self):
        r = drl.estimate(activity('4.2', date=None), profile(BASE))
        self.assertEqual(r['label'], 'Chưa đủ căn cứ')

    def test_plan_is_cumulative_and_ordered_by_date(self):
        acts = [activity('4.2', act_id='later', date='2024-12-01'), activity('4.3', act_id='first', date='2024-10-01',
                                                                               attrs={'duration_hours': 30})]
        out = drl.plan(profile(BASE), acts)
        self.assertEqual([item['activity_id'] for item in out['items']], ['first', 'later'])
        # 4.3 (10) lấy hết 5 điểm trống của mục 4; hiến máu sau đó được 0.
        self.assertEqual([item['awarded'] for item in out['items']], [5, 0])
        self.assertEqual((out['total_before'], out['final_total'], out['gained'], out['final_grade']), (70, 75, 5, 'Khá'))
        self.assertEqual(out['profile']['scores']['4'], 25)

    def test_plan_counts_duplicates_once(self):
        out = drl.plan(profile(BASE), [activity('1.9', act_id='x'), activity('1.9', act_id='x')])
        self.assertEqual([item['awarded'] for item in out['items']], [5, 0])
        self.assertEqual(out['items'][1]['label'], 'Chưa đủ căn cứ')

    def test_invalid_inputs_raise_value_error(self):
        bad_profiles = [None, profile(BASE, rule_set='X'), profile(BASE, penalty=5), profile(BASE, discipline='?'),
                        {**profile(BASE), 'scores': {'7': 1}}, {**profile(BASE), 'scores': {'1': True}},
                        {**profile(BASE), 'scores': {'1': float('nan')}}, profile(BASE, window_start='12/09/2024')]
        for bad in bad_profiles:
            with self.subTest(profile=bad), self.assertRaises(ValueError):
                drl.estimate(activity('4.2'), bad)
        for bad in [None, {}, activity('4.2', id=5), activity('4.2', activity_type='x'), activity('4.2', attrs=[1])]:
            with self.subTest(activity=bad), self.assertRaises(ValueError):
                drl.estimate(bad, profile(BASE))

    def test_api_wrappers_are_json_serializable(self):
        out = drl.api_estimate({'activity': activity('4.2'), 'profile': profile(BASE)})
        self.assertEqual(json.loads(json.dumps(out))['new_scores']['4'], 25)
        plan = drl.api_plan({'activities': [activity('4.2')], 'profile': profile(BASE)})
        self.assertEqual(json.loads(json.dumps(plan))['final_total'], 75)
        cat = drl.catalog('HCMUS_2020_QD1028')
        json.dumps(cat)
        self.assertEqual(cat['caps'], {'1': 30, '2': 20, '3': 25, '4': 25, '5': 30})
        self.assertEqual(len(cat['criteria']), 51)  # 9 + 3 + 14 + 8 + 11 + 6 tiêu chí Phụ lục A
        self.assertEqual(drl.catalog('HCMUS_DRAFT_2026')['caps']['4'], 15)


if __name__ == '__main__':
    unittest.main()
