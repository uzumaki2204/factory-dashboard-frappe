"""Run with python -m unittest discover -s tests -v (no Frappe installation needed)."""
import json
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ZONE = timezone(timedelta(hours=7))
REFERENCE = json.loads((Path(__file__).parent / 'reference/dotnet.json').read_text(encoding='utf-8'))


class Row(dict):
    __getattr__ = dict.get


class Clock(datetime):
    point = datetime(2026, 11, 17, 9, 30, tzinfo=ZONE)

    @classmethod
    def now(cls, tz=None):
        return cls.point.astimezone(tz)


frappe = types.ModuleType('frappe')
frappe.local = Row(lang='vi')
frappe.form_dict = {}
frappe.ValidationError = ValueError
frappe.PermissionError = PermissionError
frappe.DoesNotExistError = LookupError
frappe.throw = lambda text, error=ValueError: (_ for _ in ()).throw(error(text))
frappe.whitelist = lambda **kwargs: lambda fn: fn
frappe_model = types.ModuleType('frappe.model')
frappe_document = types.ModuleType('frappe.model.document')
frappe_document.Document = type('Document', (), {})
frappe_model.document = frappe_document
sys.modules['frappe.model'] = frappe_model
sys.modules['frappe.model.document'] = frappe_document
sys.modules['frappe'] = frappe
master = types.ModuleType('factory_management.api')
master._time_zone = lambda: ZONE
sys.modules.setdefault('factory_management', types.ModuleType('factory_management'))
sys.modules['factory_management.api'] = master
registry = types.ModuleType('factory_management.device_registry')
registry.ready = lambda device: device.status == 'Approved' and device.is_active
sys.modules['factory_management.device_registry'] = registry
productivity = types.ModuleType('factory_productivity.api')
productivity.scope_lines = lambda device: ['L1', 'L2']
sys.modules.setdefault('factory_productivity', types.ModuleType('factory_productivity'))
sys.modules['factory_productivity.api'] = productivity
from factory_dashboard import metrics, api, summary
from factory_dashboard.factory_dashboard.doctype.productivity_dashboard_device_config.productivity_dashboard_device_config import (
    ProductivityDashboardDeviceConfig,
)
from factory_dashboard.patches import migrate_device_config_screens


def make_device_config(**values):
    document = object.__new__(ProductivityDashboardDeviceConfig)
    defaults = dict(
        device='DEV', display_mode='single', left_line=None, left_group=None,
        right_line=None, right_group=None, primary_line=None,
        secondary_line=None, single_group=None,
    )
    for key, value in {**defaults, **values}.items():
        setattr(document, key, value)
    return document


class ParityTests(unittest.TestCase):
    def setUp(self):
        frappe.db = MagicMock()
        frappe.get_all = MagicMock(return_value=[])
        frappe.get_doc = MagicMock()
        Clock.point = datetime(2026, 11, 17, 9, 30, tzinfo=ZONE)
        self.clock = patch.object(metrics, 'datetime', Clock)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_current_target_matches_actual_dotnet_for_36_time_boundaries(self):
        for case in REFERENCE['targets']:
            with self.subTest(case=case):
                Clock.point = datetime.fromisoformat(case['now']).replace(tzinfo=ZONE)
                self.assertEqual(case['expected'], metrics._current_target(case['day'], case['target'], case['hours']))

    def test_rates_match_dotnet_ratio_rounded_to_four_places_for_both_sources(self):
        for mode in ('qc_input', 'uqqc_input'):
            for case in REFERENCE['rates']:
                with self.subTest(mode=mode, case=case):
                    self.assertEqual(case['percent'], metrics._rate(case['numerator'], case['denominator'], mode))

    def test_slot_visibility_matches_actual_dotnet_at_30_boundaries(self):
        for case in REFERENCE['slots']:
            with self.subTest(case=case):
                Clock.point = datetime.fromisoformat(case['now']).replace(tzinfo=ZONE)
                frappe.get_all.side_effect = lambda dt, **kw: ([Row(name='S1', slot_name='Ca 1', start_time=timedelta(hours=7, minutes=30), end_time=timedelta(hours=9, minutes=30), sort_order=1)] if dt == 'Time Slot' else [Row(time_slot='S1', finished_quantity=case['quantity'])])
                row = metrics._slots('C', [Row(name='R')], case['day'])[0]
                self.assertEqual(case['visible'], row['is_visible'])
                self.assertEqual(case['current'], row['is_current'])
                self.assertEqual('07:30', row['start_time'])
                self.assertEqual('09:30', row['end_time'])

    def test_reported_slot_outside_default_list_retains_definition_and_order(self):
        def query(dt, **kw):
            if dt == 'Time Slot':
                slots = [Row(name='S2', slot_name='Ca 2', start_time='09:30:00', end_time='11:30:00', sort_order=2)]
                if 'name' in kw.get('filters', {}):
                    return [Row(name='S1', slot_name='Ca 1', start_time='07:30:00', end_time='09:30:00', sort_order=1)]
                return slots
            return [Row(time_slot='S1', finished_quantity=80), Row(time_slot='S2', finished_quantity=70)]
        frappe.get_all.side_effect = query
        rows = metrics._slots('C', [Row(name='R')], '2026-11-17')
        self.assertEqual(['S1', 'S2'], [r['time_slot'] for r in rows])
        self.assertEqual([80, 150], [r['cumulative_quantity'] for r in rows])

    def test_uqqc_counts_rework_pieces_not_defect_events(self):
        frappe.get_all.return_value = [Row(event_kind='pass', quantity=95), Row(event_kind='rework', quantity=5), Row(event_kind='defect', quantity=14)]
        total, defects, events = metrics._quality('L1', 'P', '2026-11-17', 'uqqc_input')
        self.assertEqual((100, 5, 1), (total, defects, events))
        filters = frappe.get_all.call_args.kwargs['filters']
        self.assertIn(['occurred_at', '>=', '2026-11-16 17:00:00.000000'], filters)
        self.assertIn(['occurred_at', '<', '2026-11-17 17:00:00.000000'], filters)

    def test_qc_clamps_whole_defect_total_like_dotnet_not_each_defect(self):
        events = [Row(device='QC1', event_type=t, quantity_delta=q, defect=d) for t,q,d in [('CumulativeAdd',100,None),('CumulativeSubtract',-10,None),('DefectAdd',5,'D1'),('DefectSubtract',-10,'D2'),('DefectAdd',3,'D1')]]
        events.append(Row(device='QC2', event_type='CumulativeAdd', quantity_delta=999))
        frappe.get_all.side_effect = lambda dt, **kw: events if dt == 'QC Inspection Event' else [Row(name='QC1', device_name=' 001qc1-test '),Row(name='QC2',device_name='002QC2')]
        self.assertEqual((90, 3, 2), metrics._quality('L1','P','2026-11-17','qc_input'))

    def test_quality_event_pagination_does_not_truncate_at_2000(self):
        frappe.get_all.side_effect = lambda dt, **kw: [Row(quantity=1)] * (2000 if kw['start'] == 0 else 3)
        self.assertEqual(2003, len(list(metrics._events('QC Inspection Event', ['quantity'], {}))))

    def test_latest_report_is_selected_once_not_summed_with_older_report(self):
        latest = Row(name=REFERENCE['latest_report'], product='P',production_plan='PLAN',daily_target_quantity=400,working_hours=8,worker_count=20,ironing_delivery_quantity=4)
        older = Row(name='old',product='P',production_plan='PLAN',daily_target_quantity=999,working_hours=9,worker_count=99)
        frappe.get_all.side_effect = lambda dt, **kw: [latest, older] if dt == 'Productivity Report' else []
        frappe.db.get_value.side_effect = lambda dt,*args,**kw: Row(line_code='315',line_name='C5X3',company='C') if dt == 'Production Line' else '217H006E'
        with patch.object(metrics,'_plan',return_value=None), patch.object(metrics,'_quality',return_value=(0,0,0)), patch.object(metrics,'_slots',return_value=[{'quantity':80}]) as slots:
            row = metrics.line_summary('L1','2026-11-17','qc_input')
        self.assertEqual(400,row['daily_target_quantity'])
        self.assertEqual(20,row['worker_count'])
        self.assertEqual(100,row['current_target_quantity'])
        self.assertEqual(1,row['report_count'])
        self.assertEqual(0,row['defect_rate_percent'])
        self.assertTrue(row['has_defect_rate'])
        self.assertEqual([latest], slots.call_args.args[1])

    def test_plan_selection_uses_effective_plan_before_report_link_like_dotnet(self):
        plans=[Row(name='00000000-0000-0000-0000-000000000020',line_start_date='2026-11-13',shipment_date='2026-11-22'),Row(name=REFERENCE['selected_plan'],line_start_date='2026-11-16',shipment_date='2026-11-23')]
        frappe.get_all.side_effect=lambda dt,**kw: [p for p in plans if p.name==kw['filters']['name']] if 'name' in kw.get('filters',{}) else plans
        self.assertEqual(REFERENCE['selected_plan'], metrics._plan('L1','2026-11-17',Row(production_plan=plans[0].name)).name)

    def test_group_slot_flags_are_or_combined_and_dates_and_leaders_preserved(self):
        seed=dict(line='L1',line_code='315',line_name='C5X3',product_code='P',report_count=1,finished_quantity=80,daily_target_quantity=400,current_target_quantity=100,planned_quantity=450,worker_count=20,working_hours=8,ironing_delivery_quantity=4,line_leader_name='Leader',technical_leader_name='Tech',qc_total_quantity=100,defect_quantity=5,defect_events=5,plan_start_date='2026-11-10',plan_shipment_date='2026-11-21',time_slots=[dict(time_slot='S',quantity=80,sort_order=1,start_time='07:30',is_visible=True,is_current=True)])
        second={**seed,'line':'L2','plan_start_date':'2026-11-11','plan_shipment_date':'2026-11-22','time_slots':[dict(seed['time_slots'][0],quantity=0,is_visible=False,is_current=False)]}
        with patch.object(metrics,'line_summary',side_effect=[seed,second]): row=metrics.panel_summary(['L1','L2'],'Group','2026-11-17','qc_input')
        self.assertTrue(row['time_slots'][0]['is_visible'])
        self.assertTrue(row['time_slots'][0]['is_current'])
        self.assertEqual('2026-11-10',row['plan_start_date'])
        self.assertEqual('2026-11-22',row['plan_shipment_date'])
        self.assertEqual('Leader',row['line_leader_name'])
        self.assertEqual(5,row['defect_rate_percent'])
        self.assertEqual(80,row['achievement_rate_percent'])

    def test_display_defaults_to_home_line_and_dual_keeps_left_right(self):
        current=dict(config={},home_line='L2',scope_lines=['L1','L2'],company='C',factory='F')
        with patch.object(api,'profile',return_value=current),patch.object(api,'_settings',return_value=('qc_input',60)),patch.object(api,'panel_summary',side_effect=lambda lines,*args:{'source_lines':lines}),patch.object(api,'_validate_panel_scope'):
            self.assertEqual([{'source_lines':['L2']}],api.display('DEV','2026-11-17')['lines'])
            current['config']=dict(display_mode='dual',left_line='L1',right_line='L2')
            self.assertEqual([{'source_lines':['L1']},{'source_lines':['L2']}],api.display('DEV','2026-11-17')['lines'])
            current['config']['right_line']='L1'
            with self.assertRaises(PermissionError): api.display('DEV','2026-11-17')

    def test_tv_mode_override_is_read_only_and_falls_back_when_dual_is_unavailable(self):
        current = dict(
            device='DEV', device_name='TV A', home_line='L1', home_line_code='401',
            home_line_name='C1X1', scope_lines=['L1', 'L2'], company='C', factory='F',
            config=dict(display_mode='single', left_line='L1', right_line='L2'),
        )
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, '_panel_scope_error', return_value=None), \
                patch.object(api, '_validate_panel_scope'), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}):
            dual = api.display('DEV', '2026-11-17', mode='dual')
            self.assertEqual('dual', dual['display_mode'])
            self.assertEqual(['single', 'dual'], dual['supported_modes'])
            self.assertEqual([{'source_lines': ['L1']}, {'source_lines': ['L2']}], dual['lines'])
            self.assertEqual('TV A', dual['device']['name'])
            self.assertEqual('single', current['config']['display_mode'])

            current['config']['right_line'] = None
            fallback = api.display('DEV', '2026-11-17', mode='dual')
            self.assertEqual('single', fallback['display_mode'])
            self.assertEqual(['single'], fallback['supported_modes'])
            self.assertEqual([{'source_lines': ['L1']}], fallback['lines'])
            with self.assertRaises(ValueError):
                api.display('DEV', '2026-11-17', mode='unknown')

        frappe.db.set_value.assert_not_called()

    def test_display_single_uses_left_selection_and_ignores_right_backup(self):
        current = dict(
            config=dict(display_mode='single', left_line='L3', right_line='L2', primary_line='L1', single_group='G1'),
            home_line='L1', scope_lines=['L1', 'L2'], company='C', factory='F',
        )
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}), \
                patch.object(api, '_validate_panel_scope'):
            result = api.display('DEV', '2026-11-17')

        self.assertEqual('single', result['display_mode'])
        self.assertEqual([{'source_lines': ['L3']}], result['lines'])

    def test_display_single_backfills_legacy_primary_line(self):
        current = dict(
            config=dict(display_mode='single', primary_line='L2'),
            home_line='L1', scope_lines=['L1', 'L2'], company='C', factory='F',
        )
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}), \
                patch.object(api, '_validate_panel_scope'):
            result = api.display('DEV', '2026-11-17')

        self.assertEqual([{'source_lines': ['L2']}], result['lines'])

    def test_display_single_uses_left_group_as_one_combined_panel(self):
        current = dict(
            config=dict(display_mode='single', left_group='G1', right_line='L3'),
            home_line='L1', scope_lines=['L1', 'L2'], company='C', factory='F',
        )
        frappe.get_all.return_value = [Row(line='L1'), Row(line='L2')]
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, as_dict=False: (
            'G1' if fields == 'group_name' else Row(company='C', factory='F', is_active=1)
        )
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}), \
                patch.object(api, '_validate_panel_scope'):
            result = api.display('DEV', '2026-11-17')

        self.assertEqual([{'source_lines': ['L1', 'L2']}], result['lines'])

    def test_display_allows_active_same_factory_line_outside_legacy_device_pair(self):
        current = dict(
            config=dict(display_mode='single', left_line='L3'),
            home_line='L1', scope_lines=['L1', 'L2'], company='C', factory='F',
        )
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}), \
                patch.object(api, '_validate_panel_scope'):
            result = api.display('DEV', '2026-11-17')

        self.assertEqual([{'source_lines': ['L3']}], result['lines'])

    def test_display_dual_requires_both_screens(self):
        current = dict(
            config=dict(display_mode='dual', left_line='L1'),
            home_line='L1', scope_lines=['L1', 'L2'], company='C', factory='F',
        )
        with patch.object(api, 'profile', return_value=current):
            with self.assertRaises(ValueError):
                api.display('DEV', '2026-11-17')
        with patch.object(api, 'profile', return_value=current), \
                patch.object(api, '_settings', return_value=('qc_input', 60)), \
                patch.object(api, '_validate_panel_scope'), \
                patch.object(api, 'panel_summary', side_effect=lambda lines, *args: {'source_lines': lines}):
            self.assertEqual('single', api.display('DEV', '2026-11-17', mode='single')['display_mode'])

    def test_validate_panel_scope_accepts_only_active_rows_from_same_factory(self):
        def get_value(doctype, name, fields=None, as_dict=False):
            if doctype == 'Line Group':
                return Row(company='C', factory='F', is_active=1)
            return Row(
                company='C', factory='OTHER' if name == 'OUTSIDE' else 'F',
                is_active=0 if name == 'INACTIVE' else 1,
            )

        frappe.db.get_value.side_effect = get_value
        api._validate_panel_scope(None, ['L3'], 'C', 'F')
        with self.assertRaises(PermissionError):
            api._validate_panel_scope(None, ['OUTSIDE'], 'C', 'F')
        with self.assertRaises(PermissionError):
            api._validate_panel_scope(None, ['INACTIVE'], 'C', 'F')

    def test_device_config_requires_left_and_distinct_dual_panels(self):
        def get_value(doctype, name, fields=None, as_dict=False):
            if doctype == 'Factory Device':
                return Row(company='C', factory='F')
            return Row(company='C', factory='F', is_active=1)

        frappe.db.get_value.side_effect = get_value
        make_device_config(display_mode='single', left_line='L1', right_line='L2').validate()

        with self.assertRaises(ValueError):
            make_device_config(display_mode='single').validate()
        with self.assertRaises(ValueError):
            make_device_config(display_mode='dual', left_line='L1').validate()
        with self.assertRaises(ValueError):
            make_device_config(display_mode='dual', left_line='L1', right_line='L1').validate()

    def test_device_config_rejects_two_selection_types_on_one_screen(self):
        def get_value(doctype, name, fields=None, as_dict=False):
            if doctype == 'Factory Device':
                return Row(company='C', factory='F')
            return Row(company='C', factory='F', is_active=1)

        frappe.db.get_value.side_effect = get_value
        with self.assertRaises(ValueError):
            make_device_config(left_line='L1', left_group='G').validate()

    def test_device_config_accepts_valid_groups_and_rejects_invalid_or_overlapping_groups(self):
        def get_value(doctype, name, fields=None, as_dict=False):
            if doctype == 'Factory Device':
                return Row(company='C', factory='F')
            return Row(company='C', factory='F', is_active=1)

        frappe.db.get_value.side_effect = get_value
        frappe.get_all.return_value = [Row(line='L1'), Row(line='L2')]
        make_device_config(left_group='G1').validate()
        with self.assertRaises(ValueError):
            make_device_config(display_mode='dual', left_group='G1', right_line='L2').validate()

        frappe.get_all.return_value = [Row(line='L1')]
        with self.assertRaises(ValueError):
            make_device_config(left_group='G1').validate()

    def test_device_config_migration_preserves_selections_and_maps_legacy_fields(self):
        frappe.get_all.return_value = [
            Row(name='SINGLE', display_mode='single', left_line=None, left_group=None,
                right_line=None, right_group=None, primary_line='L1', secondary_line=None, single_group=None),
            Row(name='GROUP', display_mode='single', left_line=None, left_group=None,
                right_line=None, right_group=None, primary_line='L1', secondary_line=None, single_group='G1'),
            Row(name='DUAL', display_mode='dual', left_line=None, left_group=None,
                right_line=None, right_group=None, primary_line='L1', secondary_line='L2', single_group=None),
            Row(name='EXISTING', display_mode='dual', left_line='L3', left_group=None,
                right_line=None, right_group=None, primary_line='L1', secondary_line='L2', single_group=None),
            Row(name='GROUP_PRECEDENCE', display_mode='single', left_line='L1', left_group='G1',
                right_line=None, right_group=None, primary_line=None, secondary_line=None, single_group=None),
        ]

        migrate_device_config_screens.execute()

        updates = {call.args[1]: call.args[2] for call in frappe.db.set_value.call_args_list}
        self.assertEqual({'left_line': 'L1'}, updates['SINGLE'])
        self.assertEqual({'left_group': 'G1'}, updates['GROUP'])
        self.assertEqual({'left_line': 'L1', 'right_line': 'L2'}, updates['DUAL'])
        self.assertEqual({'right_line': 'L2'}, updates['EXISTING'])
        self.assertEqual({'left_line': None}, updates['GROUP_PRECEDENCE'])

    def test_full_line_payload_uses_raw_report_slots_plan_and_qc_events(self):
        plan=Row(name='PLAN',product='P',line_start_date='2026-11-10',shipment_date='2026-11-25',closed_production_date='2026-11-21',planned_quantity=450)
        report=Row(name='LATEST',product='P',production_plan='PLAN',daily_target_quantity=400,working_hours=8,worker_count=20,ironing_delivery_quantity=4)
        data={
            'Productivity Report':[report],
            'Productivity Production Plan':[plan],
            'Time Slot':[Row(name='S1',slot_name='Ca 1',start_time='7:30:00',end_time='9:30:00',sort_order=1),Row(name='S2',slot_name='Ca 2',start_time='9:30:00',end_time='11:30:00',sort_order=2)],
            'Productivity Report Time Slot':[Row(time_slot='S1',finished_quantity=80),Row(time_slot='S2',finished_quantity=0)],
            'Productivity Line Info':[Row(line_leader_name='Leader',technical_leader_name='Tech')],
            'QC Inspection Event':[Row(device='QC1',event_type='CumulativeAdd',quantity_delta=100),Row(device='QC1',event_type='DefectAdd',quantity_delta=5,defect='D')],
            'Factory Device':[Row(name='QC1',device_name='001QC1')],
        }
        frappe.get_all.side_effect=lambda dt,**kw:data[dt]
        frappe.db.get_value.side_effect=lambda dt,*a,**kw:Row(line_code='315',line_name='C5X3',company='C') if dt=='Production Line' else '216F012B'
        row=metrics.line_summary('L1','2026-11-17','qc_input')
        self.assertEqual((400,100,80,80,5),(row['daily_target_quantity'],row['current_target_quantity'],row['finished_quantity'],row['achievement_rate_percent'],row['defect_rate_percent']))
        self.assertEqual('2026-11-21',row['plan_shipment_date'])
        self.assertEqual([80,80],[x['cumulative_quantity'] for x in row['time_slots']])
        self.assertEqual([False,True],[x['is_current'] for x in row['time_slots']])

    def test_group_with_mixed_products_suppresses_combined_kpis_like_dotnet(self):
        seed=dict(line='L1',line_code='315',line_name='C5X3',product_code='P',report_count=1,finished_quantity=80,daily_target_quantity=400,current_target_quantity=100,planned_quantity=450,worker_count=20,working_hours=8,ironing_delivery_quantity=4,line_leader_name='Leader',technical_leader_name='Tech',qc_total_quantity=100,defect_quantity=5,defect_events=5,plan_start_date='2026-11-10',plan_shipment_date='2026-11-21',time_slots=[])
        with patch.object(metrics,'line_summary',side_effect=[seed,dict(seed,product_code='OTHER')]): row=metrics.panel_summary(['L1','L2'],'Group','2026-11-17','qc_input')
        self.assertTrue(row['mixed_products'])
        self.assertFalse(row['has_defect_rate'])
        self.assertEqual(0,row['finished_quantity'])
        self.assertEqual(0,row['daily_target_quantity'])
        self.assertEqual([],row['time_slots'])

    def test_group_with_single_canonical_line_data_keeps_plan_and_output(self):
        canonical = dict(
            line='310', line_code='310', line_name='C10X2', product_code='317H036A', report_count=1,
            finished_quantity=10, daily_target_quantity=150, current_target_quantity=20, planned_quantity=1578,
            worker_count=85, working_hours=9, ironing_delivery_quantity=0,
            line_leader_name='Leader', technical_leader_name='Tech',
            qc_total_quantity=0, defect_quantity=0, defect_events=0,
            plan_start_date='2026-12-07', plan_shipment_date='2027-01-06',
            time_slots=[dict(time_slot='S1', quantity=10, sort_order=1, start_time='07:30', is_visible=True, is_current=True)],
        )
        empty = dict(
            line='311', line_code='311', line_name='C11X2', product_code='', report_count=0,
            finished_quantity=0, daily_target_quantity=0, current_target_quantity=0, planned_quantity=0,
            worker_count=0, working_hours=0, ironing_delivery_quantity=0,
            line_leader_name='', technical_leader_name='',
            qc_total_quantity=0, defect_quantity=0, defect_events=0,
            plan_start_date=None, plan_shipment_date=None,
            time_slots=[dict(time_slot='S1', quantity=0, sort_order=1, start_time='07:30', is_visible=True, is_current=True)],
        )
        with patch.object(metrics, 'line_summary', side_effect=[empty, canonical]):
            row = metrics.panel_summary(['311', '310'], 'Chuyền 10-11X2', '2026-12-10', 'uqqc_input')
        self.assertFalse(row['mixed_products'])
        self.assertEqual('317H036A', row['product_code'])
        self.assertEqual('2026-12-07', row['plan_start_date'])
        self.assertEqual('2027-01-06', row['plan_shipment_date'])
        self.assertEqual(1578, row['planned_quantity'])
        self.assertEqual(10, row['finished_quantity'])
        self.assertEqual(150, row['daily_target_quantity'])
        self.assertEqual(10, row['time_slots'][0]['cumulative_quantity'])


class SummaryTests(unittest.TestCase):
    def setUp(self):
        frappe.db = MagicMock()
        frappe.utils = Row(today=lambda: '2026-11-20', now_datetime=lambda: datetime(2026, 11, 20, 15, 0))

    def test_monthly_totals_merge_group_lines_and_keep_all_time_cumulative(self):
        monthly = [
            Row(company_id='C', company_code='C', company_name='Company', factory_id='F',
                factory_code='F', factory_name='Factory', line_id=line, line_code=line,
                line_name=line, product_id=product, product_code=product, product_name=product,
                production_date=day, produced_quantity=quantity)
            for line, product, day, quantity in [
                ('L1', 'P', '2026-11-17', 80), ('L2', 'P', '2026-11-17', 70),
                ('L1', 'Q', '2026-11-18', 30),
            ]
        ]
        lifetime = [Row(company_id='C', factory_id='F', line_id='L1', line_code='L1',
                        product_code='P', produced_quantity=100),
                    Row(company_id='C', factory_id='F', line_id='L2', line_code='L2',
                        product_code='P', produced_quantity=150)]
        with patch.object(summary, '_rows', return_value=monthly), \
             patch.object(summary, '_lifetime', return_value=lifetime), \
             patch.object(summary, '_line_labels', return_value={'L1': ('G', 'Group'), 'L2': ('G', 'Group')}):
            result = summary.build_summary('2026-11-01', '2026-11-30', product_code='P')
        self.assertEqual(1, len(result['entries']))
        self.assertEqual((150, 250, 'G'),
                         (result['entries'][0]['produced_quantity'],
                          result['entries'][0]['cumulative_produced'],
                          result['entries'][0]['line_code']))
        self.assertEqual((150, 250), (result['product_totals'][0]['total_produced'],
                                      result['product_totals'][0]['cumulative_produced']))
        self.assertEqual({'P', 'Q'}, {item['code'] for item in result['products']})

    def test_summary_api_requires_approved_device_before_query(self):
        with patch.object(api, '_device', side_effect=frappe.PermissionError('blocked')), \
             patch.object(api, 'build_summary') as build:
            with self.assertRaises(frappe.PermissionError):
                api.productivity_summary('UNKNOWN')
            build.assert_not_called()

    def test_summary_rejects_long_range_and_uses_active_reports(self):
        self.assertEqual(('2026-10-01', '2026-10-20'), summary._period(None, '2026-10-20'))
        with self.assertRaises(frappe.ValidationError):
            summary._period('2026-01-01', '2026-03-01')
        frappe.db.sql.return_value = []
        summary._rows('2026-11-01', '2026-11-30', {'company_code': '', 'factory_code': '', 'product_code': ''})
        query = frappe.db.sql.call_args.args[0]
        self.assertIn('r.is_deleted = 0', query)
        self.assertIn('tabProductivity Production Plan', query)
        self.assertIn('SUM(finished_quantity)', query)


if __name__ == '__main__':
    unittest.main()
