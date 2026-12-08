"""Tests for pom2_worklist: the reviewed demo output, the order rules, and each reason to refuse an input."""

import csv
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
HEADER = "SampleBarcode,SampleType,DilutionFactor,SourceID,DestinationID,TransferVolume,DiluentVolume"
sys.path.insert(0, str(PROJECT))

import pom2_worklist  # noqa: E402


# Makes input.csv lines for up to 96 samples diluted 1:40 then 1:800, one prep each: tube T<n+1>, its own reaction well.
def two_step_samples(count: int) -> list[str]:
    lines = []
    for number in range(count):
        well = f"{'ABCDEFGH'[number // 12]}{number % 12 + 1}"
        lines += [
            f"S{number},Reactor,40,T{number + 1},{well},20,780",
            f"S{number},Reactor,800,T{number + 1},{well},10,190",
        ]
    return lines


class WorklistTest(unittest.TestCase):
    # Gives each test its own folder with copies of today's input.csv and the project's config.toml.
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.input = self.folder / "input.csv"
        self.config = self.folder / "config.toml"
        shutil.copy(DATA / "input.csv", self.input)
        shutil.copy(PROJECT / "config.toml", self.config)

    # Runs the program on the test folder's input.csv and config.toml.
    def run_program(self, *arguments: str) -> int:
        arguments = arguments or (str(self.input), "RXN0001")
        return pom2_worklist.main([*arguments, "--config", str(self.config)])

    # Returns the text of one file the program wrote.
    def output(self, name: str) -> str:
        return (self.folder / name).read_text(encoding="utf-8")

    # Returns the status VENUS would read: the one value under the "Status" header of venus_status.txt.
    def status(self) -> str:
        with (self.folder / "venus_status.txt").open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 1)
        return rows[0]["Status"]

    # Returns the rows of venus_input.csv as dictionaries.
    def worklist_rows(self) -> list[dict]:
        with (self.folder / "venus_input.csv").open(newline="", encoding="utf-8") as file:
            return list(csv.DictReader(file))

    # Replaces text in a file of the test folder, failing if the text isn't there.
    def edit(self, path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    # Writes input.csv from a header and the given lines.
    def write_input(self, lines: list[str]) -> None:
        self.input.write_text("\n".join([HEADER, *lines]) + "\n", encoding="utf-8")

    # Plants an old "OK" and worklist, runs, and expects a refusal naming the reason with neither left behind.
    def assert_refused(self, reason: str, *arguments: str) -> None:
        for name in ("venus_status.txt", "venus_input.csv", "venus_input_by_sample.csv"):
            (self.folder / name).write_text("OK\n", encoding="utf-8")
        self.assertEqual(self.run_program(*arguments), 1)
        status = self.status()
        self.assertTrue(status.startswith("ERROR:"), status)
        self.assertIn(reason, status)
        self.assertFalse((self.folder / "venus_input.csv").exists())
        self.assertFalse((self.folder / "venus_input_by_sample.csv").exists())

    # The demo: today's input gives exactly the two worklists Leo reviewed.
    def test_demo_matches_reviewed_worklists(self) -> None:
        self.assertEqual(self.run_program(), 0)
        self.assertEqual(self.status(), "OK")
        self.assertEqual(self.output("venus_input.csv"), (DATA / "expected_venus_input.csv").read_text("utf-8"))
        expected_by_sample = (DATA / "expected_venus_input_by_sample.csv").read_text("utf-8")
        self.assertEqual(self.output("venus_input_by_sample.csv"), expected_by_sample)

    # In run order, every intermediate well a row draws from was made by an earlier row, even across plates.
    def test_every_source_well_exists_before_use(self) -> None:
        lines = two_step_samples(40)  # with one 3-step chain, blocks are 3 wide: 32 chains fill Plate1
        lines += ["S40,Reactor,40,X1,H12,20,780", "S40,Reactor,800,X1,H12,10,190", "S40,Reactor,2000,X1,H12,80,120"]
        self.write_input(lines)
        self.assertEqual(self.run_program(), 0)
        made = set()
        for row in self.worklist_rows():
            if row["Source"] != "Sample":
                self.assertIn((row["Source"], row["SourceID"]), made)
            made.add((row["Intermediate"], row["IntermediateID"]))

    # Steps fill wells with no gaps, column by column in run order, and the 97th step starts Plate2 at A1.
    def test_wells_are_packed_and_continue_on_next_plate(self) -> None:
        self.write_input(two_step_samples(49))  # 98 steps: 49 at 1:40 (wells 1-49), then 49 at 1:800 (wells 50-98)
        self.assertEqual(self.run_program(), 0)
        wells = [(row["Intermediate"], row["IntermediateID"]) for row in self.worklist_rows()]
        expected = [("Plate1", f"{'ABCDEFGH'[n % 8]}{n // 8 + 1}") for n in range(96)] + [
            ("Plate2", "A1"),
            ("Plate2", "B1"),
        ]
        self.assertEqual(wells, expected)

    # A sample with three preps (three reaction wells) is three chains, and numbers like 40.0 are written as 40.
    def test_triplicates_and_plain_numbers(self) -> None:
        self.write_input([f"S1,DS,40.0,A1,{well},20,780" for well in ("B3", "B4", "B5")])
        self.assertEqual(self.run_program(), 0)
        rows = self.worklist_rows()
        self.assertEqual([row["DestinationID"] for row in rows], ["B3", "B4", "B5"])
        self.assertEqual({row["DilutionFactor"] for row in rows}, {"40"})

    # Extra columns Benchling may add are ignored.
    def test_extra_columns_are_ignored(self) -> None:
        self.edit(self.input, "DiluentVolume", "DiluentVolume,Notes")
        self.assertEqual(self.run_program(), 0)

    # Two samples sent to the same reaction well are refused.
    def test_refuses_reused_reaction_well(self) -> None:
        self.edit(self.input, "M15999-ambr_perm_d7_002,Permeate,40,B1,C3", "M15999-ambr_perm_d7_002,Permeate,40,B1,B3")
        self.edit(
            self.input, "M15999-ambr_perm_d7_002,Permeate,800,B1,C3", "M15999-ambr_perm_d7_002,Permeate,800,B1,B3"
        )
        self.assert_refused("reaction well B3 is used by both")

    # Both preps of one sample sent to the same reaction well show up as a repeated DF.
    def test_refuses_both_preps_in_one_well(self) -> None:
        self.edit(self.input, "M15925-ambr_d7_002,Reactor,40,A1,B4", "M15925-ambr_d7_002,Reactor,40,A1,B3")
        self.edit(self.input, "M15925-ambr_d7_002,Reactor,800,A1,B4", "M15925-ambr_d7_002,Reactor,800,A1,B3")
        self.assert_refused("DF 40 appears twice for the same reaction well")

    # Volumes that don't multiply out to the stated DF are refused, naming the line.
    def test_refuses_volumes_that_do_not_give_the_df(self) -> None:
        self.edit(
            self.input, "M15925-ambr_d7_002,Reactor,800,A1,B3,10,190", "M15925-ambr_d7_002,Reactor,800,A1,B3,10,180"
        )
        self.assert_refused("input.csv line 3: the volumes give DF 760, not 800")

    # Volumes outside the configured limits are refused: transfer, diluent, well size and dead volume.
    def test_refuses_volumes_outside_limits(self) -> None:
        cases = [
            ("S1,Reactor,40,A1,B3,5,195", "TransferVolume 5 uL is outside"),
            ("S1,Reactor,2,A1,B3,20,5", "DiluentVolume 5 uL is below"),
            ("S1,Reactor,60,A1,B3,20,1180", "the well would hold 1200 uL"),
            ("S1,Reactor,2,A1,B3,15,15", "leaves less than the 10 uL dead volume"),
        ]
        for line, reason in cases:
            with self.subTest(line=line):
                self.write_input([line])
                self.assert_refused(reason)

    # One prep whose rows give two sample types, or two tubes, is refused.
    def test_refuses_disagreeing_rows(self) -> None:
        self.edit(self.input, "M15925-ambr_d7_002,Reactor,800,A1,B3", "M15925-ambr_d7_002,Permeate,800,A1,B3")
        self.assert_refused("rows give different SampleType")
        shutil.copy(DATA / "input.csv", self.input)
        self.edit(self.input, "M15925-ambr_d7_002,Reactor,800,A1,B3", "M15925-ambr_d7_002,Reactor,800,A9,B3")
        self.assert_refused("rows give different SourceID")

    # One tube given for two samples, or drawn beyond its limit, is refused.
    def test_refuses_tube_problems(self) -> None:
        self.edit(self.input, "M15999-ambr_perm_d7_002,Permeate,40,B1,C3", "M15999-ambr_perm_d7_002,Permeate,40,A1,C3")
        self.edit(
            self.input, "M15999-ambr_perm_d7_002,Permeate,800,B1,C3", "M15999-ambr_perm_d7_002,Permeate,800,A1,C3"
        )
        self.assert_refused("tube A1 is given for both")
        self.write_input([f"S1,Reactor,40,A1,{well},100,3900" for well in ("B3", "B4", "B5")])
        self.edit(self.config, "max_well_volume = 1000", "max_well_volume = 5000")
        self.assert_refused("its preps draw 300 uL, more than the 250 uL allowed")

    # A run needing more intermediate plates than allowed is refused.
    def test_refuses_runs_that_do_not_fit(self) -> None:
        self.edit(self.config, "max_intermediate_plates = 5", "max_intermediate_plates = 1")
        self.write_input(two_step_samples(49))
        self.assert_refused("this run needs 2 intermediate plates; the limit is 1")

    # Malformed cells are refused: missing column, empty cell, text, nan, exponent, underscore, odd well names.
    def test_refuses_malformed_cells(self) -> None:
        cases = [
            ("DiluentVolume", "Diluent", "missing column(s): DiluentVolume"),
            ("M15925-ambr_d7_002,Reactor,40", "M15925-ambr_d7_002,,40", "input.csv line 2: empty SampleType"),
            ("B3,20,780", "B3,twenty,780", "TransferVolume 'twenty' is not a plain number"),
            ("B3,20,780", "B3,20,nan", "DiluentVolume 'nan' is not a plain number"),
            ("Reactor,40,A1", "Reactor,4e1,A1", "DilutionFactor '4e1' is not a plain number"),
            ("B3,20,780", "B3,2_0,780", "TransferVolume '2_0' is not a plain number"),
            ("A1,B3,20", "A1,b3,20", "DestinationID 'b3' is not a well name"),
            ("A1,B3,20", "A1,B03,20", "DestinationID 'B03' is not a well name"),
            ("A1,B3,20", "A1,Z99,20", "DestinationID Z99 is not on the reaction plate"),
        ]
        for old, new, reason in cases:
            with self.subTest(new=new):
                shutil.copy(DATA / "input.csv", self.input)
                self.edit(self.input, old, new)
                self.assert_refused(reason)

    # Input that isn't UTF-8 is refused with a plain explanation.
    def test_refuses_non_utf8_input(self) -> None:
        self.input.write_bytes((HEADER + "\nS1,Réacteur,40,A1,B3,20,780\n").encode("cp1252"))
        self.assert_refused("input.csv is not UTF-8 text")

    # A missing barcode, an empty barcode or a broken config.toml is refused, leaving no old "OK" behind.
    def test_refuses_bad_arguments_and_config(self) -> None:
        self.assert_refused("expected: pom2_worklist.exe <input.csv> <barcode>", str(self.input))
        self.assert_refused("no destination plate barcode was given", str(self.input), " ")
        self.edit(self.config, "plate_columns = 12", "plate_columns = 0")
        self.assert_refused("'plate_columns' must be a number from 1 to 48")
        self.config.write_text("this is not toml", encoding="utf-8")
        self.assert_refused("config.toml can't be read")
        shutil.copy(PROJECT / "config.toml", self.config)
        missing = self.folder / "missing.csv"
        self.assert_refused("can't open", str(missing), "RXN0001")

    # Outputs go beside input.csv even when --config comes first on the command line.
    def test_outputs_go_beside_input_whatever_the_argument_order(self) -> None:
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        moved = shutil.copy(self.input, other / "input.csv")
        self.assertEqual(pom2_worklist.main(["--config", str(self.config), str(moved), "RXN0001"]), 0)
        self.assertTrue((other / "venus_input.csv").exists())
        self.assertFalse((self.folder / "venus_input.csv").exists())

    # A worklist left open in another program (locked on Windows) is reported, and the run is refused.
    @unittest.skipUnless(sys.platform == "win32", "Windows locks open files")
    def test_refuses_when_old_worklist_is_locked(self) -> None:
        (self.folder / "venus_input.csv").write_text("old", encoding="utf-8")
        with (self.folder / "venus_input.csv").open(encoding="utf-8"):
            self.assertEqual(self.run_program(), 1)
        self.assertIn("can't delete the old venus_input.csv", self.status())


if __name__ == "__main__":
    unittest.main()
