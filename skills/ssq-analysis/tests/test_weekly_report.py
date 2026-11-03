"""Weekly accounting invariants; synthetic data stays in a checked temporary directory."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'ssq.py'
SPEC = importlib.util.spec_from_file_location('ssq', SCRIPT)
ssq = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ssq)


class WeeklyReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ssq-weekly-tests-')
        self.root = Path(self.temp.name).resolve()
        self.clock = patch.object(ssq, 'now', return_value=ssq.datetime(2026, 11, 9, 9, tzinfo=ssq.CN))
        self.clock.start()
        self.con = ssq.connect(self.root)

    def tearDown(self):
        self.con.close()
        self.clock.stop()
        self.assertEqual(self.root.parent, Path(tempfile.gettempdir()).resolve())
        self.assertTrue(self.root.name.startswith('ssq-weekly-tests-'))
        self.temp.cleanup()

    def draw(self, issue='2026126', day='2026-11-03', blue=8):
        ssq.merge_draws(self.con, [{'issue': issue, 'date': day, 'red': [1, 2, 3, 4, 5, 6],
                                  'blue': blue, 'source_url': ssq.HISTORY}])

    def forecast(self, issue='2026126', day='2026-11-03'):
        value = {'issue': issue, 'target_date': day, 'strategy_id': 'hot50-v1',
                 'predictions': {'hot50-v1': {'red': [1, 2, 3, 4, 5, 6], 'blue': 8}}}
        with self.con:
            self.con.execute('INSERT INTO forecasts VALUES(?,?,?,?)', (issue, day, ssq.stamp(), ssq.dumps(value)))

    def feedback(self, issue='2026126', **fields):
        return ssq.record_feedback(self.con, {'issue': issue, 'message': 'Synthetic test feedback', **fields})

    def test_previous_complete_week_and_year_boundary(self):
        report = ssq.weekly_report(self.con)
        self.assertEqual((report['week_start'], report['week_end']), ('2026-11-02', '2026-11-08'))
        self.assertTrue(report['week_complete'])
        with patch.object(ssq, 'now', return_value=ssq.datetime(2026, 11, 8, 23, 59, tzinfo=ssq.CN)):
            self.assertEqual(ssq.weekly_report(self.con)['week_start'], '2026-10-26')
        with patch.object(ssq, 'now', return_value=ssq.datetime(2027, 1, 4, 0, 1, tzinfo=ssq.CN)):
            report = ssq.weekly_report(self.con)
            self.assertEqual((report['week_start'], report['week_end']), ('2026-12-28', '2027-01-03'))

    def test_partial_financials_late_feedback_and_cumulative_cutoff(self):
        self.draw('2026125', '2026-11-01')
        self.draw()
        self.draw('2026127', '2026-11-05')
        self.draw('2026128', '2026-11-08')
        self.forecast('2026129', '2026-11-10')
        self.feedback('2026125', purchase_status='bought', spent_yuan='4.00', prize_yuan='0.00')
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='5.00')
        self.feedback('2026127', purchase_status='bought', spent_yuan='2.00')
        self.feedback('2026128', purchase_status='unknown', prize_yuan='99.00')
        self.feedback('2026129', purchase_status='bought', spent_yuan='100.00', prize_yuan='0.00')
        report = ssq.weekly_report(self.con)
        f = report['financials']
        self.assertEqual(f['bought_issues'], 2)
        self.assertEqual(f['reported_winning_issues'], 1)
        self.assertEqual((f['known_spent_yuan'], f['known_prize_yuan']), ('4.00', '5.00'))
        self.assertEqual((f['complete_issues'], f['complete_spent_yuan'], f['net_yuan']), (1, '2.00', '3.00'))
        self.assertEqual(f['missing_prize_issues'], ['2026127'])
        self.assertEqual(report['purchase_unknown_issues'], ['2026128'])
        self.assertEqual(report['cumulative_financials']['known_spent_yuan'], '8.00')
        self.assertEqual(report['cumulative_financials']['net_yuan'], '-1.00')
        self.assertTrue(all(e['feedback_updated_at'].startswith('2026-11-09') for e in report['entries']))

    def test_correction_is_not_double_counted_and_receipt_conflict_is_visible(self):
        self.draw()
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='5.00',
                      tickets=[{'red': [1, 2, 3, 4, 5, 6], 'blue': 8, 'copies': 1}])
        self.feedback(prize_yuan='0.00')
        report = ssq.weekly_report(self.con)
        self.assertEqual(report['financials']['known_spent_yuan'], '2.00')
        self.assertEqual(report['financials']['net_yuan'], '-2.00')
        self.assertEqual(report['financials']['reported_winning_issues'], 0)
        self.assertEqual(report['receipt_check_issues'], ['2026126'])
        self.assertEqual(self.con.execute('SELECT COUNT(*) FROM feedback').fetchone()[0], 2)

    def test_prediction_hits_do_not_become_actual_wins(self):
        self.draw()
        self.forecast()
        self.feedback(purchase_status='bought', spent_yuan='4.00', prize_yuan='0.00',
                      tickets=[{'red': [7, 8, 9, 10, 11, 12], 'blue': 9, 'copies': 2}])
        report = ssq.weekly_report(self.con)
        self.assertEqual(report['forecast_summary']['red_mean'], 6)
        self.assertEqual(report['forecast_summary']['blue_hits'], 1)
        self.assertEqual(report['entries'][0]['ticket_hits'], [{'red_hits': 0, 'blue_hit': 0}])
        self.assertEqual(report['receipt_check_issues'], [])
        self.assertEqual(report['financials']['reported_winning_issues'], 0)
        self.assertIn('×2', ssq.weekly_markdown(report))

    def test_feedback_without_draw_date_is_flagged_and_excluded(self):
        self.feedback('2026001', purchase_status='bought', spent_yuan='6.00', prize_yuan='5.00')
        report = ssq.weekly_report(self.con)
        self.assertEqual([p['issue'] for p in report['unassigned_feedback']], ['2026001'])
        self.assertEqual(report['financials']['bought_issues'], 0)
        self.assertIsNone(report['cumulative_financials']['known_spent_yuan'])

    def test_no_feedback_or_not_bought_does_not_fabricate_zero_results(self):
        self.draw()
        self.forecast()
        report = ssq.weekly_report(self.con)
        self.assertEqual(report['financials']['bought_issues'], 0)
        self.assertIsNone(report['financials']['known_prize_yuan'])
        self.assertIsNone(report['financials']['net_yuan'])
        self.assertEqual(report['purchase_unknown_issues'], ['2026126'])
        self.feedback(purchase_status='not_bought')
        report = ssq.weekly_report(self.con)
        self.assertEqual(report['purchase_unknown_issues'], [])
        self.assertIsNone(report['financials']['known_spent_yuan'])

    def test_current_week_pending_draw_and_invalid_weeks(self):
        self.forecast('2026129', '2026-11-10')
        report = ssq.weekly_report(self.con, '2026-11-09')
        self.assertFalse(report['week_complete'])
        self.assertEqual(report['pending_draw_issues'], ['2026129'])
        self.assertEqual(report['entries'][0]['date_source'], 'saved_forecast')
        for value in ('2026-11-03', '2026-11-16', 'invalid-date'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ssq.weekly_report(self.con, value)

    def test_saved_snapshots_are_reused_and_corrections_preserve_old_report(self):
        self.draw()
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        old_content = Path(first['artifacts']['json']).read_bytes()
        later = dict(first['report'], generated_at='2026-11-09T09:01:00+08:00')
        again = ssq.save_weekly_report(self.root, later)
        self.assertTrue(again['existing'])
        self.assertEqual(first['artifacts'], again['artifacts'])
        self.assertEqual(first['report']['generated_at'], again['report']['generated_at'])
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='0.00')
        revised = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertFalse(revised['existing'])
        self.assertNotEqual(first['artifacts'], revised['artifacts'])
        self.assertEqual(Path(first['artifacts']['json']).read_bytes(), old_content)
        self.assertEqual(len(list((self.root / 'reports' / 'weekly').glob('*.md'))), 2)

    def test_refresh_only_reuses_snapshot_and_returns_current_data_status(self):
        self.draw()
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        old_json = Path(first['artifacts']['json']).read_bytes()
        old_markdown = Path(first['artifacts']['markdown']).read_bytes()
        with self.con:
            ssq.set_meta(self.con, 'last_refresh', {'at': ssq.stamp(), 'latest_issue': '2026126',
                                                  'added': 0, 'urls': [ssq.HISTORY]})
        again = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertTrue(again['existing'])
        self.assertEqual(first['artifacts'], again['artifacts'])
        self.assertEqual(first['content_sha256'], again['content_sha256'])
        self.assertTrue(again['report']['refresh_stale'])
        self.assertFalse(again['data_status']['refresh_stale'])
        self.assertEqual(Path(first['artifacts']['json']).read_bytes(), old_json)
        self.assertEqual(Path(first['artifacts']['markdown']).read_bytes(), old_markdown)
        self.assertEqual(len(list((self.root / 'reports' / 'weekly').glob('*.json'))), 1)

    def test_unchanged_feedback_and_provenance_do_not_create_versions(self):
        self.draw()
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='0.00')
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        with patch.object(ssq, 'now', return_value=ssq.datetime(2026, 11, 9, 10, tzinfo=ssq.CN)):
            self.feedback(message='Same amounts reported again')
            repeated = ssq.weekly_report(self.con)
        self.assertNotEqual(first['report']['entries'][0]['feedback_updated_at'],
                            repeated['entries'][0]['feedback_updated_at'])
        repeated['entries'][0]['actual']['verified_at'] = '2026-11-09T10:00:00+08:00'
        repeated['entries'][0]['actual']['source_url'] = 'https://www.cwl.gov.cn/'
        again = ssq.save_weekly_report(self.root, repeated)
        self.assertTrue(again['existing'])
        self.assertEqual(first['artifacts'], again['artifacts'])

    def test_later_draw_does_not_create_another_historical_week_version(self):
        self.draw()
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        with patch.object(ssq, 'now', return_value=ssq.datetime(2026, 11, 10, 22, tzinfo=ssq.CN)):
            self.draw('2026129', '2026-11-10')
            again = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertTrue(again['existing'])
        self.assertEqual(first['artifacts'], again['artifacts'])
        self.assertEqual(again['data_status']['latest_draw']['issue'], '2026129')
        self.assertEqual(again['report']['latest_draw']['issue'], '2026126')

    def test_new_week_gets_its_own_report_even_without_purchases(self):
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        with patch.object(ssq, 'now', return_value=ssq.datetime(2026, 11, 16, 9, tzinfo=ssq.CN)):
            following = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertFalse(following['existing'])
        self.assertNotEqual(first['content_sha256'], following['content_sha256'])
        self.assertEqual(following['report']['week_start'], '2026-11-09')

    def test_new_result_or_actual_ticket_changes_create_revisions(self):
        self.forecast()
        pending = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.draw()
        settled = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertFalse(settled['existing'])
        self.assertNotEqual(pending['content_sha256'], settled['content_sha256'])
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='0.00',
                      tickets=[{'red': [1, 2, 3, 4, 5, 6], 'blue': 7, 'copies': 1}])
        bought = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.feedback(tickets=[{'red': [1, 2, 3, 4, 5, 6], 'blue': 6, 'copies': 1}])
        corrected = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertFalse(corrected['existing'])
        self.assertNotEqual(bought['content_sha256'], corrected['content_sha256'])
        self.assertEqual(bought['report']['entries'][0]['ticket_hits'],
                         corrected['report']['entries'][0]['ticket_hits'])

    def test_earlier_week_feedback_changes_the_reported_cumulative_totals(self):
        self.draw('2026125', '2026-11-01')
        first = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.feedback('2026125', purchase_status='bought', spent_yuan='2.00', prize_yuan='0.00')
        corrected = ssq.save_weekly_report(self.root, ssq.weekly_report(self.con))
        self.assertFalse(corrected['existing'])
        self.assertEqual(first['report']['entries'], corrected['report']['entries'])
        self.assertEqual(corrected['report']['cumulative_financials']['net_yuan'], '-2.00')

    def test_legacy_snapshots_are_reused_without_renaming_or_overwriting(self):
        self.draw()
        report = ssq.weekly_report(self.con)
        folder = self.root / 'reports' / 'weekly'
        folder.mkdir(parents=True)
        paths = []
        for at in ('2026-11-09T08:00:00+08:00', '2026-11-09T08:30:00+08:00'):
            legacy = dict(report, generated_at=at, last_refresh={'at': at})
            legacy_hash = ssq.digest({k: v for k, v in legacy.items() if k != 'generated_at'})
            path = folder / f"{report['week_start']}-{legacy_hash}.json"
            path.write_text(json.dumps(legacy), encoding='utf-8')
            path.with_suffix('.md').write_text(ssq.weekly_markdown(legacy), encoding='utf-8')
            paths.append(path)
        original_bytes = {p: p.read_bytes() for p in folder.iterdir()}
        reused = ssq.save_weekly_report(self.root, report)
        self.assertTrue(reused['existing'])
        self.assertEqual(Path(reused['artifacts']['json']), paths[0])
        self.assertEqual({p: p.read_bytes() for p in folder.iterdir()}, original_bytes)

    def test_stale_data_still_reports_confirmed_money(self):
        self.draw()
        self.feedback(purchase_status='bought', spent_yuan='2.00', prize_yuan='0.00')
        report = ssq.weekly_report(self.con)
        self.assertTrue(report['refresh_stale'])
        self.assertEqual(report['financials']['net_yuan'], '-2.00')
        with self.con:
            ssq.set_meta(self.con, 'last_refresh', {'at': ssq.stamp(), 'latest_issue': '2026126'})
        self.assertFalse(ssq.weekly_report(self.con)['refresh_stale'])

    def test_cli_creates_both_report_formats_in_selected_data_directory(self):
        self.draw()
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--data-dir', str(self.root),
                                 'weekly-report', '--week-start', '2026-10-26', '--save'],
                                capture_output=True, encoding='utf-8', check=True)
        payload = json.loads(result.stdout)
        self.assertEqual(payload['report']['week_start'], '2026-10-26')
        for path in payload['artifacts'].values():
            artifact = Path(path).resolve()
            self.assertTrue(artifact.is_relative_to(self.root))
            self.assertTrue(artifact.is_file())


if __name__ == '__main__':
    unittest.main()
