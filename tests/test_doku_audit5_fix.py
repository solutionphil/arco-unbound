# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Audit 5, documentation and test hygiene (2026-12-14): the SSH login of the image is named where the install
needs it; the MCU-only revert notes send the owner through MCUs -> display -> eMMC and promise no main board
button; the by-hand display step checks the factory firmware; the MCU rescue intro no longer says "always"; the
AMS port release of one test no longer reaches another test (or the real /tmp)."""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
REAL_RELEASE = '/tmp/arco-ams-port.release'


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as fh:
        return fh.read()


class SshLoginNamed(unittest.TestCase):
    """the install step needs an SSH login; the docs name it, as the FAQ does for root"""

    def test_quickstart_step_2(self):
        q = read('docs', 'QUICKSTART.md')
        step2 = q[q.index('## 2. Run the installer'):q.index('## 3.')]
        self.assertIn('**`mks`**', step2)
        self.assertIn('**`makerbase`**', step2)
        self.assertIn('`passwd`', step2)

    def test_readme_quick_install(self):
        r = read('README.md')
        self.assertIn('password `makerbase` unless you changed it', r)

    def test_faq_network_answer(self):
        f = read('docs', 'FAQ.md')
        part = f[f.index('**Which network is the printer meant for?**'):f.index('**Can I log in as root?**')]
        self.assertIn('user `mks`, password `makerbase`', part)
        self.assertIn('run `passwd`', part)


class RevertNotesOrder(unittest.TestCase):
    """README-FLASH-BACK-TO-BUSTER.txt is step 1 of three, not the whole way back"""

    def setUp(self):
        self.t = read('revert-to-buster', 'README-FLASH-BACK-TO-BUSTER.txt')

    def test_names_the_fixed_order_and_the_full_guides(self):
        self.assertIn('1. MCUs  ->  2. display  ->  3. eMMC', self.t)
        self.assertIn('PACKAGE-START-HERE.txt', self.t)
        self.assertIn('unbound  then  i  then  b', self.t)
        self.assertIn('factory display firmware (PACKAGE-START-HERE.txt, Step 2)', self.t)

    def test_no_eMMC_right_after_the_MCUs(self):
        self.assertNotIn('Now swap the eMMC to Buster', self.t)
        self.assertNotIn('LAST step here', self.t)

    def test_no_main_board_button(self):
        self.assertNotIn('BOOT0', self.t)
        flasher = read('revert-to-buster', 'flash-buster-mcus.sh')
        self.assertIn('it has no buttons for that', flasher)      # what the script really says


class ByHandDisplayStep(unittest.TestCase):
    """the by-hand factory display flash uses --factory, like the guided way"""

    def test_package_guide(self):
        t = read('revert-to-buster', 'PACKAGE-START-HERE.txt')
        self.assertIn('display-flash.sh /home/mks/printer_data/gcodes/USB/<factory>.tft --factory', t)
        self.assertIn('do NOT go on with Step 3', t)
        self.assertNotIn('START-HERE.txt / .pdf', t)
        self.assertNotIn('dd if=/dev/mmcblk1 of=buster.img', t)

    def test_faq(self):
        self.assertIn('USB/<file>.tft --factory', read('docs', 'FAQ.md'))

    def test_guided_way_uses_the_same_option(self):
        self.assertIn('display-flash.sh" "$tft" --baud 115200 --factory', read('scripts', '_arco-lib.sh'))


class ImageSourceOffer(unittest.TestCase):
    """the GPL parts of the release image: exact versions and a written offer, like the Buster MCU binaries"""

    def setUp(self):
        t = read('THIRD-PARTY-NOTICES.md')
        self.part = t[t.index('## Source of the release image'):t.index('## Trademarks')]
        self.all = t

    def test_versions_of_this_release(self):
        for s in ('`6.18.30-current-rockchip64`', '2022.07_armbian-2022.07-Se092-P66a8-Hd9fb-Vfc88-Bd0d2-R448a',
                  'Device tree blobs', 'klipper/tree/e6c3e65f', 'moonraker/tree/43264ce', 'crowsnest/tree/13d772b',
                  '~/mainsail/release_info.json', '~/fluidd/release_info.json', 'release\n**1.2.13**'):
            self.assertIn(s, self.part)

    def test_written_offer(self):
        self.assertIn('**Written offer.**', self.part)
        self.assertIn('for at least three years after it last distributed the image', self.part)
        self.assertIn("open an issue on the project's GitHub page", self.part)

    def test_table_rows_point_to_it(self):
        self.assertEqual(self.all.count('[below](#source-of-the-release-image)'), 2)


class McuRescueIntro(unittest.TestCase):
    def test_no_always_for_the_main_board(self):
        m = read('docs', 'MCU-FLASH.md')
        self.assertNotIn('the board can always be\nflashed again', m)
        self.assertIn('The main board has no such buttons', m)


class AmsPortReleaseStaysInItsTest(unittest.TestCase):
    """test_released_ports_keep_it (audit 4) releases the ports for 900 s; a motion test run after it in the same
    process must not find the ports released, and the real /tmp file must not be written"""

    def test_release_then_restart_in_one_run(self):
        existed = os.path.exists(REAL_RELEASE)
        import test_arco_ams_audit4 as a4
        import test_arco_ams_motion as tm
        loader = unittest.TestLoader()
        suite = unittest.TestSuite([
            loader.loadTestsFromName('TestSlotForgottenWithoutAms.test_released_ports_keep_it', a4),
            loader.loadTestsFromName('TestColourChange.test_loaded_channel_is_kept_across_a_restart', tm),
        ])
        result = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
        self.assertEqual(result.testsRun, 2)
        self.assertTrue(result.wasSuccessful(), [str(e[1]) for e in result.errors + result.failures])
        if not existed:
            self.assertFalse(os.path.exists(REAL_RELEASE))

    def test_suite_wide_path_is_private(self):
        import test_arco_ams  # noqa: F401  (sets the suite-wide path)
        import arco_ams
        self.assertNotEqual(arco_ams.RELEASE_FILE, REAL_RELEASE)


if __name__ == '__main__':
    unittest.main()
