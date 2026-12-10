# Copyright (c) 2026, Frappe and Contributors
# See license.txt

from inspect import signature
from unittest.mock import patch

import frappe
from frappe.core.doctype.scheduled_job_type.scheduled_job_type import run_scheduled_job
from frappe.tests.utils import FrappeTestCase
from frappe.utils.background_jobs import enqueue as frappe_enqueue

from press.overrides import PressScheduledJobType

POLL_PENDING_JOBS = "press.press.doctype.agent_job.agent_job.poll_pending_jobs"


class TestPressScheduledJobType(FrappeTestCase):
	def tearDown(self):
		frappe.db.rollback()

	def get_job_type(self, method):
		return frappe.get_doc({"doctype": "Scheduled Job Type", "method": method, "frequency": "All"})

	def test_scheduled_job_type_uses_press_controller(self):
		self.assertIsInstance(self.get_job_type(POLL_PENDING_JOBS), PressScheduledJobType)

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=False)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_goes_to_front_of_queue(self, enqueue, _):
		self.assertTrue(self.get_job_type(POLL_PENDING_JOBS).enqueue(force=True))

		self.assertTrue(enqueue.call_args.kwargs["at_front"])

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=False)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_sends_only_arguments_that_frappes_run_scheduled_job_accepts(self, enqueue, _):
		self.get_job_type(POLL_PENDING_JOBS).enqueue(force=True)

		enqueue_options = signature(frappe_enqueue).parameters
		job_arguments = {}
		for name, value in enqueue.call_args.kwargs.items():
			if name not in enqueue_options:
				job_arguments[name] = value
		# The worker calls run_scheduled_job(**job_arguments): bind raises TypeError where it would fail
		bound = signature(run_scheduled_job).bind(**job_arguments)
		self.assertEqual(bound.arguments["job_type"], POLL_PENDING_JOBS)

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=True)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_is_not_enqueued_twice(self, enqueue, _):
		self.assertFalse(self.get_job_type(POLL_PENDING_JOBS).enqueue(force=True))

		enqueue.assert_not_called()

	@patch.object(PressScheduledJobType, "is_event_due", return_value=False)
	@patch("press.overrides.enqueue")
	def test_poll_pending_jobs_is_not_enqueued_before_it_is_due(self, enqueue, _):
		self.assertFalse(self.get_job_type(POLL_PENDING_JOBS).enqueue())

		enqueue.assert_not_called()

	@patch.object(PressScheduledJobType, "is_job_in_queue", return_value=False)
	@patch("frappe.core.doctype.scheduled_job_type.scheduled_job_type.enqueue")
	def test_other_jobs_keep_frappe_behaviour(self, enqueue, _):
		self.get_job_type("press.press.doctype.site.site.sync_sites").enqueue(force=True)

		# The fork passes at_front=False, Frappe 16 leaves it out
		self.assertFalse(enqueue.call_args.kwargs.get("at_front"))
