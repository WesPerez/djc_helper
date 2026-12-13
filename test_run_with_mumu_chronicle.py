import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import TestCase, mock

import run_with_mumu_chronicle as chronicle


def ui_root(*texts):
    root = ET.Element("hierarchy")
    for text in texts:
        ET.SubElement(root, "node", text=text)
    return root


def task_rows(*states):
    return {
        name: {"state": states[i] if i < len(states) else "done", "y_fraction": 0.35 + 0.11 * i}
        for i, name in enumerate(chronicle.TASK_VISUAL_ORDER)
    }


class ChronicleStartupTests(TestCase):
    def test_daily_signin_checkmark_follows_today_cell_after_scrolling(self):
        width, height = 400, 800
        for title_y in (0.07, 0.58):
            with self.subTest(title_y=title_y):
                rows = [bytearray([242, 245, 249] * width) for _ in range(height)]
                for y in range(int(height * (title_y + 0.10)), int(height * (title_y + 0.18))):
                    for x in range(180, 220):
                        rows[y][x * 3 : x * 3 + 3] = bytes((249, 144, 153))

                # The two separate characters of “今日” must not count as a tick.
                for left in (186, 204):
                    for y in range(int(height * (title_y + 0.155)), int(height * (title_y + 0.17))):
                        for x in range(left, left + 10):
                            rows[y][x * 3 : x * 3 + 3] = bytes((0, 0, 0))
                self.assertFalse(
                    chronicle.daily_signin_today_checked_pixels(width, height, 3, rows, title_y)
                )

                mark_y = int(height * (title_y + 0.155))
                for step in range(22):
                    x = 188 + step
                    y = mark_y + (step if step < 6 else 12 - step)
                    for dy in range(3):
                        rows[y + dy][x * 3 : x * 3 + 3] = bytes((0, 0, 0))
                self.assertTrue(
                    chronicle.daily_signin_today_checked_pixels(width, height, 3, rows, title_y)
                )

    def test_daily_signin_already_claimed_skips_tapping(self):
        with mock.patch.object(
            chronicle, "capture_daily_signin_state",
            return_value={"state": "done", "y_fraction": 0.58},
        ):
            with mock.patch.object(chronicle, "tap_fraction") as tap_mock:
                self.assertEqual(chronicle.claim_daily_signin_reward("cli", "0", 1080, 1920), 0)
        tap_mock.assert_not_called()

    def test_daily_signin_does_not_treat_partner_label_as_own_reward(self):
        width, height, channels = 200, 400, 3
        rows = [bytearray([242, 245, 250] * width) for _ in range(height)]
        for y in range(190, 210):
            for x in range(154, 180):
                rows[y][x * 3 : x * 3 + 3] = bytes((150, 150, 150))

        self.assertEqual(
            chronicle.classify_task_button_pixels(
                width, height, channels, rows, 0.5, x_fractions=(0.57, 0.735)
            ),
            "unknown",
        )
        for y in range(197, 203):
            for x in range(125, 140):
                rows[y][x * 3 : x * 3 + 3] = bytes((255, 40, 65))
        self.assertEqual(
            chronicle.classify_task_button_pixels(
                width, height, channels, rows, 0.5, x_fractions=(0.57, 0.735)
            ),
            "claim",
        )

    def test_daily_signin_claim_retries_and_requires_confirmed_done_state(self):
        states = [
            {"state": "claim", "y_fraction": 0.58},
            {"state": "claim", "y_fraction": 0.61},
            {"state": "done", "y_fraction": 0.61},
        ]
        with mock.patch.object(chronicle, "capture_daily_signin_state", side_effect=states):
            with mock.patch.object(chronicle, "finish_claim_dialogs"):
                with mock.patch.object(chronicle, "tap_fraction") as tap_mock:
                    self.assertEqual(chronicle.claim_daily_signin_reward("cli", "0", 1080, 1920), 1)

        self.assertEqual(
            tap_mock.call_args_list,
            [
                mock.call("cli", "0", 1080, 1920, 0.675, 0.58),
                mock.call("cli", "0", 1080, 1920, 0.675, 0.61),
            ],
        )

    def test_daily_signin_claim_fails_when_click_does_not_claim_reward(self):
        with mock.patch.object(
            chronicle, "capture_daily_signin_state",
            return_value={"state": "claim", "y_fraction": 0.58},
        ):
            with mock.patch.object(chronicle, "finish_claim_dialogs"):
                with mock.patch.object(chronicle, "tap_fraction") as tap_mock:
                    with self.assertRaisesRegex(RuntimeError, "仍未确认成功"):
                        chronicle.claim_daily_signin_reward("cli", "0", 1080, 1920)
        self.assertEqual(tap_mock.call_count, 2)

    def test_reward_verification_rejects_unclaimed_daily_signin(self):
        with mock.patch.object(chronicle, "open_chronicle_task_list"):
            with mock.patch.object(
                chronicle, "capture_daily_signin_state",
                return_value={"state": "claim", "y_fraction": 0.58},
            ):
                with mock.patch.object(chronicle, "find_visible_claim_buttons", return_value=[]) as scan_mock:
                    self.assertFalse(chronicle.verify_no_claimable_chronicle_rewards("cli", "0", 1080, 1920))
        scan_mock.assert_not_called()

    def test_daily_signin_detector_rejects_unrecognized_page(self):
        width, height = 100, 200
        rows = [bytearray([245, 245, 245] * width) for _ in range(height)]
        with self.assertRaisesRegex(RuntimeError, "未能定位 DNF助手签到卡片"):
            chronicle.find_daily_signin_state_pixels(width, height, 3, rows)

    def test_run_chronicle_app_tasks_does_not_prelaunch_app_without_tasks(self):
        with mock.patch.object(chronicle, "launch_dnf_helper") as launch_mock:
            with mock.patch.object(chronicle, "query_screen_size", side_effect=RuntimeError("screen unavailable")):
                with self.assertRaisesRegex(RuntimeError, "screen unavailable"):
                    chronicle.run_chronicle_app_tasks("cli", "0")

        launch_mock.assert_not_called()

    def test_run_command_captures_output(self):
        output = chronicle.run_command(
            [sys.executable, "-c", "print('bounded command output')"],
            timeout=5,
        )

        self.assertEqual(output.strip(), "bounded command output")

    def test_run_command_enforces_hard_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            chronicle.run_command(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                timeout=0.1,
            )

    def test_visual_detection_reads_all_tasks_without_ui_dump_or_scrolling(self):
        rows = task_rows("claim", "todo")
        with mock.patch.object(chronicle, "capture_screen") as capture, mock.patch.object(
            chronicle, "read_png_rgb", return_value=()
        ), mock.patch.object(chronicle, "visual_task_states", return_value=rows), mock.patch.object(
            chronicle, "dump_ui", side_effect=RuntimeError("could not get idle state")
        ) as dump, mock.patch.object(chronicle, "swipe_fraction") as swipe:
            self.assertEqual(chronicle.wait_for_task_rows("cli", "0", 1080, 1920), rows)
        capture.assert_called_once()
        dump.assert_not_called()
        swipe.assert_not_called()

    def test_run_chronicle_task_safely_invalidates_page_after_error(self):
        with mock.patch.object(chronicle, "log") as log_mock, mock.patch.object(
            chronicle, "tap_task_row", side_effect=RuntimeError("task failed")
        ):
            result = chronicle.run_chronicle_task_safely(
                chronicle.TASK_VISUAL_ORDER[0], mock.Mock(), "cli", "0", 1080, 1920, task_rows("todo")
            )
        self.assertIsNone(result)
        self.assertIn("将继续后续任务", log_mock.call_args.args[0])

    def run_app_with_mocks(self, initial, rewards_verified=True):
        def patch(name, **kwargs):
            patcher = mock.patch.object(chronicle, name, **kwargs)
            self.addCleanup(patcher.stop)
            return patcher.start()

        patch("query_screen_size", return_value=(1080, 1920))
        self.open_list = patch("open_chronicle_task_list", side_effect=[initial, task_rows()])
        self.claim_rewards = patch("claim_all_chronicle_rewards", return_value=0)
        self.verify_tasks = patch("verify_chronicle_tasks_completed", return_value=True)
        self.verify_rewards = patch("verify_no_claimable_chronicle_rewards", return_value=rewards_verified)
        self.stop_app = patch("stop_dnf_helper_app")
        chronicle.run_chronicle_app_tasks("cli", "0")

    def test_run_chronicle_app_tasks_closes_app_after_reward_verification(self):
        self.run_app_with_mocks(task_rows())
        self.open_list.assert_called_once()
        self.claim_rewards.assert_called_once()
        self.verify_tasks.assert_called_once()
        self.verify_rewards.assert_called_once()
        self.stop_app.assert_called_once_with("cli", "0")

    def test_run_chronicle_app_tasks_keeps_app_open_when_rewards_remain(self):
        with self.assertRaisesRegex(RuntimeError, "仍有待领取奖励"):
            self.run_app_with_mocks(task_rows(), rewards_verified=False)
        self.stop_app.assert_not_called()

    def test_claim_ready_rows_first_and_refresh_positions_before_every_tap(self):
        initial = task_rows("todo", "claim", "claim")
        second = task_rows("todo", "done", "claim")
        second[chronicle.TASK_VISUAL_ORDER[2]]["y_fraction"] = 0.62
        after_trip = task_rows("claim")
        after_trip[chronicle.TASK_VISUAL_ORDER[0]]["y_fraction"] = 0.41
        with mock.patch.object(chronicle, "view_region_ranking", return_value=after_trip) as trip, mock.patch.object(
            chronicle, "wait_for_task_rows", side_effect=[second, task_rows("todo"), task_rows()]
        ) as reads, mock.patch.object(chronicle, "finish_claim_dialogs") as dialogs, mock.patch.object(
            chronicle, "tap_fraction"
        ) as taps:
            self.run_app_with_mocks(initial)
        self.assertEqual([call.args[-1] for call in taps.call_args_list], [0.35 + 0.11, 0.62, 0.35, 0.41])
        self.assertEqual(reads.call_count, 3)
        self.assertEqual(dialogs.call_count, 3)
        trip.assert_called_once()
        self.assertEqual(self.open_list.call_count, 2)  # initial plus independent final verification
        self.stop_app.assert_called_once()

    def test_four_outstanding_tasks_return_and_claim_without_per_button_restarts(self):
        initial = task_rows(*(["todo"] * 4))
        returns = []
        claims = []
        for index in range(4):
            returns.append(task_rows(*(["done"] * index + ["claim"] + ["todo"] * (3 - index))))
            claims.append(task_rows(*(["done"] * (index + 1) + ["todo"] * (3 - index))))
        root = ui_root()
        ET.SubElement(root, "node", {
            "text": "分享",
            "resource-id": chronicle.DNF_HELPER_PACKAGE + ":id/funcation",
            "bounds": "[910,60][1030,120]",
        })
        with mock.patch.object(chronicle.time, "sleep"), mock.patch.object(
            chronicle, "return_to_task_list", side_effect=returns
        ) as trips, mock.patch.object(chronicle, "wait_for_task_rows", side_effect=claims), mock.patch.object(
            chronicle, "finish_claim_dialogs"
        ) as dialogs, mock.patch.object(chronicle, "tap_task_row") as actions, mock.patch.object(
            chronicle, "tap_fraction"
        ) as details, mock.patch.object(chronicle, "swipe_fraction") as scroll, mock.patch.object(
            chronicle, "dump_ui", return_value=root
        ), mock.patch.object(chronicle, "tap") as share, mock.patch.object(chronicle, "back") as back:
            self.run_app_with_mocks(initial)
        self.assertEqual([c.args[-1]["state"] for c in actions.call_args_list], ["todo", "claim"] * 4)
        self.assertEqual(trips.call_count, 4)
        self.assertEqual(dialogs.call_count, 4)
        self.assertEqual(details.call_count, 2)
        share.assert_called_once_with("cli", "0", 970, 90)
        back.assert_called_once()
        scroll.assert_called_once()
        self.assertEqual(self.open_list.call_count, 2)
        self.stop_app.assert_called_once()

    @mock.patch.object(chronicle.time, "sleep")
    def test_retry_failed_task_rechecks_page_before_tapping(self, _sleep):
        with mock.patch.object(chronicle, "tap_task_row", side_effect=RuntimeError("interrupted")) as actions:
            # Reload after failure, then another independent read at the end.
            with mock.patch.object(chronicle, "query_screen_size", return_value=(1080, 1920)), mock.patch.object(
                chronicle, "open_chronicle_task_list", side_effect=[task_rows("todo"), task_rows(), task_rows()]
            ) as reload_page, mock.patch.object(
                chronicle, "claim_all_chronicle_rewards", return_value=0
            ), mock.patch.object(chronicle, "verify_chronicle_tasks_completed", return_value=True), mock.patch.object(
                chronicle, "verify_no_claimable_chronicle_rewards", return_value=True
            ), mock.patch.object(chronicle, "stop_dnf_helper_app") as stop:
                chronicle.run_chronicle_app_tasks("cli", "0")
        self.assertEqual(reload_page.call_count, 3)
        actions.assert_called_once()
        stop.assert_called_once()

    @mock.patch.object(chronicle.time, "sleep")
    def test_task_credit_delay_does_not_repeat_the_action(self, _sleep):
        name = chronicle.TASK_VISUAL_ORDER[0]
        task = mock.Mock(return_value=task_rows("todo"))
        with mock.patch.object(chronicle, "tap_task_row") as tap, mock.patch.object(
            chronicle, "capture_visual_task_states", return_value=task_rows("claim")
        ), mock.patch.object(chronicle, "wait_for_task_rows", return_value=task_rows()), mock.patch.object(
            chronicle, "finish_claim_dialogs"
        ), mock.patch.object(chronicle, "open_chronicle_task_list") as reload_page:
            result = chronicle.run_chronicle_task_safely(name, task, "cli", "0", 1080, 1920, task_rows("todo"))
        self.assertEqual(result, task_rows())
        task.assert_called_once()
        self.assertEqual(tap.call_count, 2)
        reload_page.assert_not_called()

    def test_task_return_failure_reopens_once_before_using_any_coordinate(self):
        task = mock.Mock(side_effect=RuntimeError("blocked"))
        with mock.patch.object(chronicle, "tap_task_row") as tap, mock.patch.object(
            chronicle, "open_chronicle_task_list", return_value=task_rows()
        ) as reopen:
            result = chronicle.run_chronicle_task_safely(
                chronicle.TASK_VISUAL_ORDER[0], task, "cli", "0", 1080, 1920, task_rows("todo")
            )
        self.assertEqual(result, task_rows())
        tap.assert_called_once()
        reopen.assert_called_once()

    def test_cold_start_retries_home_shortcut_at_its_new_position(self):
        def shortcut(left):
            root = ui_root()
            ET.SubElement(root, "node", {
                "text": "编年有礼",
                "resource-id": chronicle.DNF_HELPER_PACKAGE + ":id/access_title",
                "bounds": f"[{left},266][{left + 200},296]",
            })
            return root

        with mock.patch.object(chronicle, "open_dnf_home_fresh", return_value=shortcut(40)) as start, mock.patch.object(
            chronicle, "current_dnf_activity", return_value=chronicle.DNF_HELPER_MAIN_ACTIVITY
        ), mock.patch.object(chronicle, "dismiss_startup_update_dialog", return_value=shortcut(260)), mock.patch.object(
            chronicle, "wait_for_task_rows", return_value=task_rows()
        ), mock.patch.object(chronicle, "tap") as tap, mock.patch.object(chronicle.time, "sleep"):
            chronicle.open_chronicle_task_list("cli", "0", 1080, 1920)
        self.assertEqual(tap.call_args_list, [mock.call("cli", "0", 140, 281), mock.call("cli", "0", 360, 281)])
        start.assert_called_once()

    def test_return_from_detail_does_not_back_out_of_restored_webview(self):
        with mock.patch.object(chronicle, "back") as back, mock.patch.object(
            chronicle, "current_dnf_activity", return_value=chronicle.DNF_HELPER_WEBVIEW_ACTIVITY
        ), mock.patch.object(chronicle, "wait_for_task_rows", return_value=task_rows()) as wait:
            self.assertEqual(chronicle.return_to_task_list("cli", "0", 1080, 1920, from_detail=True), task_rows())
        back.assert_called_once()
        wait.assert_called_once()

    def test_return_from_detail_uses_home_without_force_stop(self):
        with mock.patch.object(chronicle, "back") as back, mock.patch.object(
            chronicle, "current_dnf_activity", side_effect=["CircleActivity", chronicle.DNF_HELPER_MAIN_ACTIVITY]
        ), mock.patch.object(chronicle, "open_chronicle_task_list") as reopen:
            chronicle.return_to_task_list("cli", "0", 1080, 1920, from_detail=True)
        self.assertEqual(back.call_count, 2)
        reopen.assert_called_once_with("cli", "0", 1080, 1920, launch_first=False)

    def test_png_decoder_keeps_rgba_channels_and_row_order(self):
        if chronicle.QImage is None:
            self.skipTest("Qt not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frame.png"
            image = chronicle.QImage(3, 2, chronicle.QImage.Format_RGBA8888)
            image.fill(0xff123456)
            image.setPixel(2, 1, 0x80ffeedd)
            self.assertTrue(image.save(str(path)))
            decoded = chronicle.read_png_rgb(path)
            with mock.patch.object(chronicle, "QImage", None):
                fallback = chronicle.read_png_rgb(path)
        self.assertEqual(decoded, fallback)
        self.assertEqual(decoded[3][1][-4:], bytes([255, 238, 221, 128]))

    def test_failed_pull_cannot_reuse_prior_screen(self):
        with tempfile.TemporaryDirectory() as directory:
            screenshot = Path(directory) / "screen.png"
            screenshot.write_bytes(b"stale")
            with mock.patch.object(chronicle, "SCREENSHOT_LOCAL_PATH", screenshot), mock.patch.object(
                chronicle, "adb_shell", return_value="captured"
            ), mock.patch.object(chronicle, "adb_pull"):
                with self.assertRaisesRegex(RuntimeError, "截图传输失败"):
                    chronicle.capture_screen("cli", "0")

    def test_reward_scan_stops_only_after_two_unchanged_swipes(self):
        with mock.patch.object(
            chronicle, "read_reward_page", side_effect=[([], 1), ([], 1), ([], 2), ([], 2), ([], 2)]
        ), mock.patch.object(chronicle, "swipe_fraction") as swipe, mock.patch.object(chronicle.time, "sleep"):
            self.assertTrue(chronicle.scan_reward_pages("cli", "0", 1080, 1920, False, 6))
        self.assertEqual(swipe.call_count, 4)

    def test_reward_scan_checks_buttons_even_when_signature_is_unchanged(self):
        with mock.patch.object(
            chronicle, "read_reward_page", side_effect=[([], 1), ([], 1), ([0.77], 1)]
        ), mock.patch.object(chronicle, "swipe_fraction"), mock.patch.object(chronicle.time, "sleep"):
            self.assertFalse(chronicle.scan_reward_pages("cli", "0", 1080, 1920, False, 6))

    def test_reward_scan_does_not_repeat_unconfirmed_tap(self):
        with mock.patch.object(
            chronicle, "read_reward_page", side_effect=[([0.77], 1), ([0.771], 1)]
        ), mock.patch.object(chronicle, "tap_fraction") as tap, mock.patch.object(chronicle, "finish_claim_dialogs"):
            with self.assertRaisesRegex(RuntimeError, "无法确认奖励"):
                chronicle.scan_reward_pages("cli", "0", 1080, 1920, True, 6)
        tap.assert_called_once()

    def test_xml_does_not_borrow_adjacent_card_button(self):
        root = ui_root()
        first = ET.SubElement(root, "node")
        ET.SubElement(first, "node", text=chronicle.TASK_VISUAL_ORDER[0])
        second = ET.SubElement(root, "node")
        ET.SubElement(second, "node", text=chronicle.TASK_VISUAL_ORDER[1])
        ET.SubElement(second, "node", text="领取", bounds="[12,32][56,87]")
        self.assertEqual(chronicle.find_task_action(root, chronicle.TASK_VISUAL_ORDER[0]), (None, None))


    def test_verify_chronicle_tasks_completed_requires_two_done_snapshots(self):
        done = {
            task_name: {"state": "done", "y_fraction": 0.25 + index * 0.1}
            for index, task_name in enumerate(chronicle.TASK_VISUAL_ORDER)
        }
        changed = {task_name: dict(state) for task_name, state in done.items()}
        changed[chronicle.TASK_VISUAL_ORDER[2]]["state"] = "todo"

        with mock.patch.object(
            chronicle,
            "capture_visual_task_states",
            side_effect=(done, changed),
        ):
            with mock.patch.object(chronicle.time, "sleep"):
                self.assertFalse(chronicle.verify_chronicle_tasks_completed("cli", "0"))

    def test_verify_chronicle_tasks_completed_accepts_two_done_snapshots(self):
        done = {
            task_name: {"state": "done", "y_fraction": 0.25 + index * 0.1}
            for index, task_name in enumerate(chronicle.TASK_VISUAL_ORDER)
        }

        with mock.patch.object(
            chronicle,
            "capture_visual_task_states",
            side_effect=(done, done),
        ):
            with mock.patch.object(chronicle.time, "sleep"):
                self.assertTrue(chronicle.verify_chronicle_tasks_completed("cli", "0"))

    def test_task_title_profiles_fail_closed_on_wrong_page(self):
        chronicle.validate_task_title_profiles(dict(chronicle.TASK_TITLE_PROFILES))
        mismatched = dict(chronicle.TASK_TITLE_PROFILES)
        mismatched[chronicle.TASK_VISUAL_ORDER[0]] = tuple(
            value + 3 for value in mismatched[chronicle.TASK_VISUAL_ORDER[0]]
        )

        with self.assertRaisesRegex(RuntimeError, "任务标题.*不一致"):
            chronicle.validate_task_title_profiles(mismatched)

    def test_capture_visual_task_states_skips_non_task_card(self):
        width = height = 100
        channels = 3
        rows = [bytearray([245, 245, 245] * width) for _ in range(height)]
        detected_rows = [0.20, 0.32, 0.44, 0.56, 0.68]
        signin_profile = (9,) * 32
        task_profiles = list(chronicle.TASK_TITLE_PROFILES.values())
        row_profiles = [signin_profile, *task_profiles]

        with mock.patch.object(chronicle, "capture_screen"):
            with mock.patch.object(
                chronicle,
                "read_png_rgb",
                return_value=(width, height, channels, rows),
            ):
                with mock.patch.object(
                    chronicle,
                    "find_task_row_y_fractions",
                    return_value=detected_rows,
                ):
                    with mock.patch.object(
                        chronicle,
                        "compute_task_title_profile",
                        side_effect=row_profiles,
                    ):
                        with mock.patch.object(
                            chronicle,
                            "classify_task_button_pixels",
                            return_value="done",
                        ):
                            states = chronicle.capture_visual_task_states("cli", "0")

        self.assertEqual(
            [states[name]["y_fraction"] for name in chronicle.TASK_VISUAL_ORDER],
            detected_rows[1:],
        )
        self.assertTrue(all(state["state"] == "done" for state in states.values()))

    def test_single_instance_mutex_rejects_duplicate_workflow(self):
        if chronicle.os.name != "nt":
            self.skipTest("Windows named mutex test")

        name = f"Local\\djc_helper_test_{uuid.uuid4().hex}"
        mutex = chronicle.acquire_single_instance_mutex(name)
        try:
            with self.assertRaisesRegex(RuntimeError, "拒绝重复启动"):
                chronicle.acquire_single_instance_mutex(name)
        finally:
            chronicle.release_single_instance_mutex(mutex)

    def test_run_djc_helper_has_bounded_timeout(self):
        process = mock.Mock(pid=12345)
        process.wait.side_effect = subprocess.TimeoutExpired("main.py", 1)
        root_process = mock.Mock()
        root_process.children.return_value = []

        with mock.patch.object(chronicle.subprocess, "Popen", return_value=process):
            with mock.patch.object(chronicle.psutil, "Process", return_value=root_process):
                with mock.patch.object(chronicle.psutil, "wait_procs", return_value=([], [])):
                    with self.assertRaisesRegex(TimeoutError, "超过 1 秒"):
                        chronicle.run_djc_helper(timeout_seconds=1)

        root_process.terminate.assert_called_once()

    def test_run_chronicle_app_stage_retries_from_readiness_check(self):
        with mock.patch.object(chronicle, "ensure_mumu_started") as ensure_mock:
            with mock.patch.object(chronicle, "require_dnf_helper_installed"):
                with mock.patch.object(
                    chronicle,
                    "run_chronicle_app_tasks",
                    side_effect=(RuntimeError("transient"), None),
                ) as task_mock:
                    with mock.patch.object(chronicle.time, "sleep"):
                        chronicle.run_chronicle_app_stage("cli", "0", 30)

        self.assertEqual(ensure_mock.call_count, 2)
        self.assertEqual(task_mock.call_count, 2)

    def test_main_records_partial_failure_in_final_status(self):
        args = mock.Mock(
            skip_app_tasks=False,
            skip_djc_helper=False,
            mumu_cli=None,
            vmindex="0",
            startup_timeout=30,
            helper_timeout=30,
            include_weekly_topic=False,
        )
        statuses = []

        with mock.patch.object(chronicle, "find_mumu_cli", return_value="cli"):
            with mock.patch.object(
                chronicle,
                "run_chronicle_app_stage",
                side_effect=RuntimeError("app failed"),
            ):
                with mock.patch.object(chronicle, "run_djc_helper", return_value=0):
                    with mock.patch.object(chronicle, "log"):
                        with mock.patch.object(
                            chronicle,
                            "write_run_status",
                            side_effect=lambda status: statuses.append(dict(status)),
                        ):
                            exit_code = chronicle.run_workflow(args)

        self.assertEqual(exit_code, 1)
        self.assertEqual(statuses[-1]["app_tasks"], "failed")
        self.assertEqual(statuses[-1]["djc_helper"], "succeeded")
        self.assertFalse(statuses[-1]["success"])
        self.assertEqual(statuses[-1]["exit_code"], 1)
        self.assertIsNotNone(statuses[-1]["completed_at"])

    def test_run_workflow_finalizes_status_after_keyboard_interrupt(self):
        args = mock.Mock(
            skip_app_tasks=False,
            skip_djc_helper=False,
            mumu_cli=None,
            vmindex="0",
            startup_timeout=30,
            helper_timeout=30,
            include_weekly_topic=False,
        )
        statuses = []

        with mock.patch.object(chronicle, "find_mumu_cli", side_effect=KeyboardInterrupt):
            with mock.patch.object(chronicle, "log"):
                with mock.patch.object(
                    chronicle,
                    "write_run_status",
                    side_effect=lambda status: statuses.append(dict(status)),
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        chronicle.run_workflow(args)

        self.assertEqual(statuses[-1]["exit_code"], 130)
        self.assertFalse(statuses[-1]["success"])
        self.assertIsNotNone(statuses[-1]["completed_at"])
        self.assertIn("中断", statuses[-1]["error"])

    def test_run_workflow_does_not_defer_mumu_when_native_dnf_is_running(self):
        args = mock.Mock(
            skip_app_tasks=False,
            skip_djc_helper=True,
            mumu_cli=None,
            vmindex="0",
            startup_timeout=30,
            helper_timeout=30,
            include_weekly_topic=False,
        )
        call_order = []

        def find_cli_side_effect(*_args, **_kwargs):
            call_order.append("find_cli")
            return "cli"

        def stage_side_effect(*_args, **_kwargs):
            call_order.append("stage")

        native_dnf = mock.Mock(
            info={"pid": 1001, "name": "DNF.exe", "exe": r"C:\Games\DNF.exe"}
        )
        with mock.patch.object(
            chronicle.psutil,
            "process_iter",
            return_value=[native_dnf],
        ) as process_iter_mock:
            with mock.patch.object(chronicle, "find_mumu_cli", side_effect=find_cli_side_effect):
                with mock.patch.object(
                    chronicle,
                    "run_chronicle_app_stage",
                    side_effect=stage_side_effect,
                ):
                    with mock.patch.object(chronicle, "write_run_status"):
                        with mock.patch.object(chronicle, "log"):
                            exit_code = chronicle.run_workflow(args)

        self.assertEqual(exit_code, 0)
        self.assertEqual(call_order, ["find_cli", "stage"])
        process_iter_mock.assert_not_called()

    def test_stop_dnf_helper_app_only_force_stops_dnf_package(self):
        with mock.patch.object(chronicle, "force_stop_app") as force_stop_mock:
            with mock.patch.object(
                chronicle,
                "app_info",
                return_value='{"state": "stopped"}',
            ):
                chronicle.stop_dnf_helper_app("cli", "0")

        force_stop_mock.assert_called_once_with(
            "cli",
            "0",
            chronicle.DNF_HELPER_PACKAGE,
        )

    def test_dismiss_startup_update_dialog_uses_android_back(self):
        roots = iter((ui_root("版本更新", "取消"), ui_root("DNF端游")))

        with mock.patch.object(chronicle, "dump_ui", side_effect=lambda *args, **kwargs: next(roots)):
            with mock.patch.object(chronicle, "back") as back_mock:
                self.assertTrue(chronicle.dismiss_startup_update_dialog("cli", "0"))

        back_mock.assert_called_once_with("cli", "0", count=1, delay=2)

    def test_dismiss_startup_update_dialog_is_noop_without_prompt(self):
        with mock.patch.object(chronicle, "dump_ui", return_value=ui_root("DNF端游")):
            with mock.patch.object(chronicle, "back") as back_mock:
                self.assertFalse(chronicle.dismiss_startup_update_dialog("cli", "0"))

        back_mock.assert_not_called()

    def test_dismiss_startup_update_dialog_uses_screenshot_when_ui_unavailable(self):
        with mock.patch.object(chronicle, "dump_ui", side_effect=RuntimeError("dump failed")):
            with mock.patch.object(chronicle, "screenshot_has_update_dialog", return_value=False):
                with mock.patch.object(chronicle, "log") as log_mock:
                    self.assertFalse(chronicle.dismiss_startup_update_dialog("cli", "0"))

        self.assertIn("改用截图检查版本更新提示", log_mock.call_args.args[0])

    def test_dismiss_startup_update_dialog_uses_screenshot_after_close(self):
        with mock.patch.object(
            chronicle,
            "dump_ui",
            side_effect=(ui_root("版本更新"), RuntimeError("dump failed")),
        ):
            with mock.patch.object(chronicle, "screenshot_has_update_dialog", return_value=False):
                with mock.patch.object(chronicle, "back") as back_mock:
                    with mock.patch.object(chronicle, "log") as log_mock:
                        self.assertTrue(chronicle.dismiss_startup_update_dialog("cli", "0"))

        back_mock.assert_called_once_with("cli", "0", count=1, delay=2)
        self.assertIn("改用截图复核", log_mock.call_args.args[0])

    def test_dismiss_startup_update_dialog_fails_closed_without_any_evidence(self):
        with mock.patch.object(chronicle, "dump_ui", side_effect=RuntimeError("dump failed")):
            with mock.patch.object(
                chronicle,
                "screenshot_has_update_dialog",
                side_effect=RuntimeError("screenshot failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "均无法确认"):
                    chronicle.dismiss_startup_update_dialog("cli", "0")

    def test_dismiss_startup_update_dialog_can_detect_and_close_from_screenshot(self):
        with mock.patch.object(chronicle, "dump_ui", side_effect=RuntimeError("dump failed")):
            with mock.patch.object(
                chronicle,
                "screenshot_has_update_dialog",
                side_effect=(True, False),
            ):
                with mock.patch.object(chronicle, "back") as back_mock:
                    self.assertTrue(chronicle.dismiss_startup_update_dialog("cli", "0"))

        back_mock.assert_called_once_with("cli", "0", count=1, delay=2)

    def test_update_dialog_pixel_detector_requires_blue_link_and_dimmed_background(self):
        width = height = 100
        rows = [bytearray([100, 100, 100] * width) for _ in range(height)]
        for y in range(39, 61):
            for x in range(27, 73):
                index = x * 3
                rows[y][index : index + 3] = bytes((245, 245, 245))
        for x in range(35, 45):
            index = x * 3
            rows[52][index : index + 3] = bytes((20, 160, 220))

        self.assertTrue(chronicle.looks_like_update_dialog_pixels(width, height, 3, rows))

        bright_rows = [bytearray([245, 245, 245] * width) for _ in range(height)]
        self.assertFalse(chronicle.looks_like_update_dialog_pixels(width, height, 3, bright_rows))

    def test_finish_claim_dialogs_continues_after_dismissing_update(self):
        with mock.patch.object(chronicle.time, "sleep"):
            with mock.patch.object(
                chronicle,
                "dismiss_startup_update_dialog",
                return_value=ui_root(),
            ):
                with mock.patch.object(chronicle, "tap_fraction") as tap_mock, mock.patch.object(
                    chronicle, "capture_screen"
                ), mock.patch.object(chronicle, "read_png_rgb", return_value=()), mock.patch.object(
                    chronicle, "looks_like_update_dialog_pixels", return_value=False
                ), mock.patch.object(chronicle, "has_reward_overlay", return_value=True):
                    chronicle.finish_claim_dialogs("cli", "0", 1080, 1920)

        self.assertEqual(
            tap_mock.call_args_list,
            [
                mock.call("cli", "0", 1080, 1920, 0.668, 0.584),
                mock.call("cli", "0", 1080, 1920, 0.5, 0.595),
            ],
        )

    def test_dialog_taps_stop_as_soon_as_the_list_is_visible(self):
        width = height = 100
        dimmed = [bytearray([120] * 300) for _ in range(height)]
        for y in range(36, 63):
            dimmed[y][60:240] = bytes([245] * 180)
        bright = [bytearray([255] * 300) for _ in range(height)]
        for y in range(24, 35):
            bright[y] = bytearray([242, 245, 249] * width)
        frames = [(width, height, 3, dimmed), (width, height, 3, bright)]
        with mock.patch.object(chronicle.time, "sleep"), mock.patch.object(
            chronicle, "dismiss_startup_update_dialog"
        ), mock.patch.object(chronicle, "capture_screen"), mock.patch.object(
            chronicle, "read_png_rgb", side_effect=frames
        ), mock.patch.object(chronicle, "tap_fraction") as tap:
            chronicle.finish_claim_dialogs("cli", "0", width, height)
        tap.assert_called_once_with("cli", "0", width, height, 0.668, 0.584)

    def test_direct_success_dialog_taps_actual_button_then_stops(self):
        root = ui_root("获得奖励")
        ET.SubElement(root, "node", text="知道了", bounds="[350,950][650,1050]")
        with mock.patch.object(chronicle.time, "sleep"), mock.patch.object(
            chronicle, "dismiss_startup_update_dialog", return_value=root
        ), mock.patch.object(chronicle, "capture_screen"), mock.patch.object(
            chronicle, "read_png_rgb", return_value=()
        ), mock.patch.object(chronicle, "looks_like_update_dialog_pixels", return_value=False), mock.patch.object(
            chronicle, "has_reward_overlay", side_effect=[True, False]
        ), mock.patch.object(chronicle, "find_task_row_y_fractions", return_value=[0.4]), mock.patch.object(
            chronicle, "tap"
        ) as tap:
            chronicle.finish_claim_dialogs("cli", "0", 1080, 1920)
        tap.assert_called_once_with("cli", "0", 500, 1000)

    def test_unknown_page_blocks_dialog_taps(self):
        blank = (100, 100, 3, [bytes(300)] * 100)
        with mock.patch.object(chronicle.time, "sleep"), mock.patch.object(
            chronicle, "dismiss_startup_update_dialog"
        ), mock.patch.object(chronicle, "capture_screen"), mock.patch.object(
            chronicle, "read_png_rgb", return_value=blank
        ), mock.patch.object(chronicle, "tap_fraction") as tap:
            with self.assertRaisesRegex(RuntimeError, "未确认领奖弹窗"):
                chronicle.finish_claim_dialogs("cli", "0", 100, 100)
        tap.assert_not_called()

    def test_missing_signin_scrolls_back_but_capture_error_never_scrolls(self):
        with mock.patch.object(chronicle.time, "sleep"), mock.patch.object(
            chronicle, "capture_daily_signin_state",
            side_effect=[chronicle.SigninNotVisible(), {"state": "done"}, RuntimeError("capture failed")],
        ), mock.patch.object(chronicle, "swipe_fraction") as swipe, mock.patch.object(
            chronicle, "restore_task_rows"
        ) as restore:
            self.assertTrue(chronicle.check_daily_signin("cli", "0", 1080, 1920, False))
            with self.assertRaisesRegex(RuntimeError, "capture failed"):
                chronicle.check_daily_signin("cli", "0", 1080, 1920, False)
        swipe.assert_called_once()
        restore.assert_called_once()

    def test_unaligned_red_marker_is_never_tapped(self):
        with mock.patch.object(chronicle, "capture_screen"), mock.patch.object(
            chronicle, "read_png_rgb", return_value=()
        ), mock.patch.object(chronicle, "find_task_row_y_fractions", return_value=[0.4, 0.5]), mock.patch.object(
            chronicle, "visual_task_states", return_value=task_rows()
        ), mock.patch.object(chronicle, "find_visible_claim_buttons", return_value=[0.62]), mock.patch.object(
            chronicle, "tap_fraction"
        ) as tap:
            with self.assertRaisesRegex(RuntimeError, "未对齐"):
                chronicle.scan_reward_pages("cli", "0", 1080, 1920, True, 6)
        tap.assert_not_called()

    def test_parse_app_state_accepts_clean_and_prefixed_json(self):
        self.assertEqual(chronicle.parse_app_state('{"state": "running"}'), "running")
        self.assertEqual(
            chronicle.parse_app_state('warning before json {"state": "stopped"}'),
            "stopped",
        )
        self.assertIsNone(chronicle.parse_app_state("not json"))

    def test_dump_ui_retries_command_timeouts_as_read_failures(self):
        timeout = subprocess.TimeoutExpired("uiautomator dump", 2)
        with mock.patch.object(chronicle, "adb_shell", side_effect=timeout) as adb_mock:
            with mock.patch.object(chronicle.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "无法读取 DNF助手页面结构"):
                    chronicle.dump_ui("cli", "0", attempts=2, command_timeout=2)

        self.assertEqual(adb_mock.call_count, 2)

    def test_open_dnf_home_fresh_falls_back_to_mumu_launch(self):
        with mock.patch.object(chronicle, "force_stop_app"):
            with mock.patch.object(chronicle, "adb_shell", return_value="Starting activity"):
                with mock.patch.object(
                    chronicle,
                    "wait_for_app_running",
                    return_value=(False, '{"state": "stopped"}'),
                ):
                    with mock.patch.object(chronicle, "launch_dnf_helper") as launch_mock:
                        with mock.patch.object(
                            chronicle,
                            "dismiss_startup_update_dialog",
                        ) as dismiss_mock:
                            with mock.patch.object(chronicle.time, "sleep"):
                                chronicle.open_dnf_home_fresh("cli", "0")

        launch_mock.assert_called_once_with("cli", "0")
        dismiss_mock.assert_called_once_with("cli", "0", return_root=True)

    def test_open_dnf_home_fresh_recovers_app_after_launch_failure(self):
        with mock.patch.object(chronicle, "force_stop_app"):
            with mock.patch.object(chronicle, "adb_shell", return_value="Starting activity"):
                with mock.patch.object(
                    chronicle,
                    "wait_for_app_running",
                    side_effect=((False, '{"state": "stopped"}'), (False, '{"state": "stopped"}')),
                ):
                    with mock.patch.object(
                        chronicle,
                        "launch_dnf_helper",
                        side_effect=(RuntimeError("first launch failed"), None),
                    ) as launch_mock:
                        with mock.patch.object(chronicle.time, "sleep"):
                            with self.assertRaisesRegex(RuntimeError, "first launch failed"):
                                chronicle.open_dnf_home_fresh("cli", "0")

        self.assertEqual(launch_mock.call_count, 2)
