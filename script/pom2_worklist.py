"""POM2 worklist builder.

Turns the Benchling export (input.csv) into venus_input.csv: one row per dilution step, in the order VENUS pipettes.
Usage: pom2_worklist.exe <input.csv> <destination plate barcode>. Settings are in config.toml beside the program.
Exit code 0 (and Status "OK" in venus_status.txt) means the worklist is ready; anything else means it was refused.
"""

import argparse
import contextlib
import csv
import math
import re
import sys
import tomllib
from pathlib import Path

# Column names of input.csv and venus_input.csv, in the order they appear in each file's header line.
INPUT_COLUMNS = [
    "SampleBarcode",
    "SampleType",
    "DilutionFactor",
    "SourceID",
    "DestinationID",
    "TransferVolume",
    "DiluentVolume",
]
OUTPUT_COLUMNS = [
    "SampleBarcode",
    "DestinationBarcode",
    "SampleType",
    "DilutionFactor",
    "Source",
    "SourceID",
    "Intermediate",
    "IntermediateID",
    "DestinationID",
    "TransferVolume",
    "DiluentVolume",
    "TransferToFinal",
]
NUMBER_COLUMNS = ["DilutionFactor", "TransferVolume", "DiluentVolume"]
PLAIN_NUMBER = re.compile(r"\d+(\.\d+)?")  # digits with an optional decimal part: no signs, exponents or "nan"
WELL_NAME = re.compile(r"([A-Z]+)([1-9]\d*)")  # capital row letter(s), then a column number without leading zeros

# The output files have fixed names beside input.csv, because VENUS finds them by name. VENUS must check for exit
# code 0 (venus_status.txt then has a "Status" column holding "OK") before it uses the worklist.
WORKLIST_FILE = "venus_input.csv"
BY_SAMPLE_FILE = "venus_input_by_sample.csv"
STATUS_FILE = "venus_status.txt"

TEXT_SETTINGS = ["plate_name_prefix", "source_name", "plate_rows", "reaction_plate_rows"]
NUMBER_SETTINGS = {  # setting: (lowest, highest) allowed
    "plate_columns": (1, 48),
    "max_intermediate_plates": (1, 20),
    "reaction_plate_columns": (1, 48),
    "min_transfer_volume": (0.1, 5000),
    "max_transfer_volume": (0.1, 5000),
    "min_diluent_volume": (0, 5000),
    "max_well_volume": (1, 50000),
    "min_left_volume": (0, 1000),
    "reaction_transfer_volume": (0.1, 1000),
    "max_sample_draw_volume": (1, 50000),
    "dilution_factor_tolerance": (0, 0.1),
}


class WorklistError(Exception):
    """A problem that stops the worklist from being written; the message says what and where."""


# Finds the folder the program runs from, so config.toml is found beside the .exe as well as beside this file.
def program_folder() -> Path:
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent


# Reads the command line: the input file, the destination plate barcode and, optionally, another settings file.
def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build venus_input.csv from the Benchling input.csv.")
    parser.add_argument("input", type=Path, help="input.csv exported from Benchling")
    parser.add_argument("barcode", help="barcode of the destination (reaction) plate, scanned by VENUS")
    parser.add_argument("--config", type=Path, default=program_folder() / "config.toml", help="settings file")
    try:
        return parser.parse_args(arguments)
    except SystemExit:
        raise WorklistError(
            "expected: pom2_worklist.exe <input.csv> <barcode> (put quotes around a path or barcode with spaces)"
        ) from None


# Reads config.toml and checks that every setting is present and within its allowed range.
def load_config(path: Path) -> dict:
    try:
        with path.open("rb") as file:
            config = tomllib.load(file)
    except OSError as error:
        raise WorklistError(f"config.toml can't be read: {path} ({error.strerror})") from None
    except tomllib.TOMLDecodeError as error:
        raise WorklistError(f"config.toml can't be read: {error}") from None
    for name in TEXT_SETTINGS:
        if not isinstance(config.get(name), str) or not config[name].strip():
            raise WorklistError(f"config.toml: '{name}' must be a non-empty text value")
    for name, (lowest, highest) in NUMBER_SETTINGS.items():
        value = config.get(name)
        if not isinstance(value, int | float) or not lowest <= value <= highest:
            raise WorklistError(f"config.toml: '{name}' must be a number from {lowest} to {highest}")
    for name in ("plate_rows", "reaction_plate_rows"):
        if not re.fullmatch("[A-Z]+", config[name]) or len(set(config[name])) < len(config[name]):
            raise WorklistError(f"config.toml: '{name}' must be different capital letters, like ABCDEFGH")
    if config["min_transfer_volume"] > config["max_transfer_volume"]:
        raise WorklistError("config.toml: min_transfer_volume is larger than max_transfer_volume")
    return config


# Reads input.csv, skipping blank lines; every other line is checked by check_row.
def read_input(path: Path, config: dict) -> list[dict]:
    rows = []
    try:
        with path.open(newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            missing = [name for name in INPUT_COLUMNS if name not in (reader.fieldnames or [])]
            if missing:
                raise WorklistError(f"input.csv is missing column(s): {', '.join(missing)}")
            for cells in reader:
                row = {name: (cells[name] or "").strip() for name in INPUT_COLUMNS}
                if any(row.values()):
                    rows.append(check_row(row, reader.line_num, config))
    except UnicodeDecodeError:
        raise WorklistError("input.csv is not UTF-8 text; export it again from Benchling as CSV") from None
    except OSError as error:
        raise WorklistError(f"can't open {path} ({error.strerror})") from None
    if not rows:
        raise WorklistError("input.csv has no sample rows")
    return rows


# Checks one input row: no empty cells, plain numbers, well names written like B3, and a reaction well on the plate.
def check_row(row: dict, line: int, config: dict) -> dict:
    where = f"input.csv line {line}"
    empty = [name for name in INPUT_COLUMNS if not row[name]]
    if empty:
        raise WorklistError(f"{where}: empty {', '.join(empty)}")
    for name in NUMBER_COLUMNS:
        if not PLAIN_NUMBER.fullmatch(row[name]):
            raise WorklistError(f"{where}: {name} '{row[name]}' is not a plain number like 20 or 12.5")
        row["_" + name] = float(row[name])
    for name in ("SourceID", "DestinationID"):
        if not WELL_NAME.fullmatch(row[name]):
            raise WorklistError(f"{where}: {name} '{row[name]}' is not a well name like B3")
    letters, number = WELL_NAME.fullmatch(row["DestinationID"]).groups()
    if (
        len(letters) > 1
        or letters not in config["reaction_plate_rows"]
        or int(number) > config["reaction_plate_columns"]
    ):
        raise WorklistError(f"{where}: DestinationID {row['DestinationID']} is not on the reaction plate")
    row["_line"] = line
    return row


# Groups rows into chains, one per sample prep (same sample barcode and reaction well), each ordered by DF.
def group_chains(rows: list[dict]) -> list[list[dict]]:
    chains: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        chains.setdefault((row["SampleBarcode"], row["DestinationID"]), []).append(row)
    return [sorted(chain, key=lambda step: step["_DilutionFactor"]) for chain in chains.values()]


# Checks one chain: one tube and sample type, volumes that multiply out to each DF, and wells that keep enough liquid.
def validate_chain(chain: list[dict], config: dict) -> None:
    for name in ("SourceID", "SampleType"):
        if len({step[name] for step in chain}) > 1:
            raise WorklistError(
                f"{chain[0]['SampleBarcode']} to {chain[0]['DestinationID']}: rows give different {name}"
            )
    dilution = 1.0
    for index, step in enumerate(chain):
        where = f"input.csv line {step['_line']}"
        transfer = step["_TransferVolume"]
        diluent = step["_DiluentVolume"]
        volume = transfer + diluent
        if index > 0 and step["_DilutionFactor"] == chain[index - 1]["_DilutionFactor"]:
            raise WorklistError(f"{where}: DF {step['DilutionFactor']} appears twice for the same reaction well")
        if not config["min_transfer_volume"] <= transfer <= config["max_transfer_volume"]:
            low, high = config["min_transfer_volume"], config["max_transfer_volume"]
            raise WorklistError(f"{where}: TransferVolume {transfer:g} uL is outside the allowed {low:g}-{high:g} uL")
        if diluent < config["min_diluent_volume"]:
            raise WorklistError(f"{where}: DiluentVolume {diluent:g} uL is below {config['min_diluent_volume']:g} uL")
        if volume > config["max_well_volume"]:
            raise WorklistError(f"{where}: the well would hold {volume:g} uL (limit {config['max_well_volume']:g} uL)")
        dilution *= volume / transfer
        if abs(dilution - step["_DilutionFactor"]) > config["dilution_factor_tolerance"] * step["_DilutionFactor"]:
            raise WorklistError(f"{where}: the volumes give DF {dilution:g}, not {step['DilutionFactor']}")
        is_last = index == len(chain) - 1
        taken = config["reaction_transfer_volume"] if is_last else chain[index + 1]["_TransferVolume"]
        if volume - taken < config["min_left_volume"]:
            raise WorklistError(
                f"{where}: the well holds {volume:g} uL, so taking {taken:g} uL leaves less than "
                f"the {config['min_left_volume']:g} uL dead volume"
            )


# Checks across chains: each reaction well is used once, each tube holds one sample, and no tube is drawn too far.
def check_across_chains(chains: list[list[dict]], config: dict) -> None:
    well_sample: dict[str, str] = {}
    tube_sample: dict[str, str] = {}
    tube_drawn: dict[str, float] = {}
    for chain in chains:
        sample, well, tube = chain[0]["SampleBarcode"], chain[0]["DestinationID"], chain[0]["SourceID"]
        if well in well_sample:
            raise WorklistError(f"reaction well {well} is used by both {well_sample[well]} and {sample}")
        well_sample[well] = sample
        if tube_sample.setdefault(tube, sample) != sample:
            raise WorklistError(f"tube {tube} is given for both {tube_sample[tube]} and {sample}")
        tube_drawn[tube] = tube_drawn.get(tube, 0) + chain[0]["_TransferVolume"]
        if tube_drawn[tube] > config["max_sample_draw_volume"]:
            raise WorklistError(
                f"tube {tube} ({sample}): its preps draw {tube_drawn[tube]:g} uL, more than the "
                f"{config['max_sample_draw_volume']:g} uL allowed"
            )


# Gives every step an intermediate well with no gaps, to save plates: steps are taken in run order (lowest DF first,
# then input order) and fill each plate column from top to bottom, then the next column, then the next plate.
def assign_wells(chains: list[list[dict]], config: dict) -> list[list[tuple[int, int, str]]]:
    rows = config["plate_rows"]
    wells_per_plate = len(rows) * config["plate_columns"]
    run_order_steps = sorted(
        (step["_DilutionFactor"], chain_index, step_index)
        for chain_index, chain in enumerate(chains)
        for step_index, step in enumerate(chain)
    )
    plates_needed = math.ceil(len(run_order_steps) / wells_per_plate)
    if plates_needed > config["max_intermediate_plates"]:
        raise WorklistError(
            f"this run needs {plates_needed} intermediate plates; the limit is {config['max_intermediate_plates']}"
        )
    placed: dict[tuple[int, int], tuple[int, int, str]] = {}
    for position, (_, chain_index, step_index) in enumerate(run_order_steps):
        plate, place_on_plate = divmod(position, wells_per_plate)
        column, row = divmod(place_on_plate, len(rows))
        placed[chain_index, step_index] = (plate + 1, column + 1, rows[row])
    return [
        [placed[chain_index, step_index] for step_index in range(len(chain))]
        for chain_index, chain in enumerate(chains)
    ]


# Writes a number the plain way: 40 rather than 40.0, and 12.5 as it is.
def plain_number(value: float) -> str:
    return str(int(value)) if value.is_integer() else str(value)


# Turns each step into an output row; a chain's first step draws from the sample tube, later ones from the last well.
def build_rows(chains: list[list[dict]], barcode: str, config: dict) -> list[dict]:
    output = []
    for prep, (chain, chain_wells) in enumerate(zip(chains, assign_wells(chains, config), strict=True)):
        source, source_id = config["source_name"], chain[0]["SourceID"]
        for index, (step, (plate, column, row)) in enumerate(zip(chain, chain_wells, strict=True)):
            intermediate, well = f"{config['plate_name_prefix']}{plate}", f"{row}{column}"
            output.append(
                {
                    **step,
                    **{name: plain_number(step["_" + name]) for name in NUMBER_COLUMNS},
                    "DestinationBarcode": barcode,
                    "Source": source,
                    "SourceID": source_id,
                    "Intermediate": intermediate,
                    "IntermediateID": well,
                    "TransferToFinal": "TRUE" if index == len(chain) - 1 else "FALSE",
                    "_prep": prep,
                    "_plate": plate,
                    "_column": column,
                    "_row": row,
                }
            )
            source, source_id = intermediate, well
    return output


# Checks the whole input and returns one output row per dilution step, still unsorted.
def build_worklist(rows: list[dict], barcode: str, config: dict) -> list[dict]:
    if not barcode:
        raise WorklistError("no destination plate barcode was given")
    chains = group_chains(rows)
    for chain in chains:
        validate_chain(chain, config)
    check_across_chains(chains, config)
    return build_rows(chains, barcode, config)


# VENUS order: lowest DF first (so every source well already exists), then plate, column and row (one column per pass).
def run_order(row: dict) -> tuple[float, int, int, str]:
    return row["_DilutionFactor"], row["_plate"], row["_column"], row["_row"]


# Reading order for scientists: each sample's preps together, each prep's steps by DF.
def sample_order(row: dict) -> tuple[str, int, float]:
    return row["SampleBarcode"], row["_prep"], row["_DilutionFactor"]


# Writes rows through a temporary file and then renames it, so VENUS never reads a half-written worklist.
def write_csv(path: Path, rows: list[dict]) -> None:
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, OUTPUT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


# Deletes an earlier run's files, so a refused run never leaves an old worklist or an old "OK" behind.
def remove_outputs(folder: Path) -> None:
    for name in (STATUS_FILE, WORKLIST_FILE, BY_SAMPLE_FILE):
        for path in (folder / name, (folder / name).with_suffix(".tmp")):
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                raise WorklistError(
                    f"can't delete the old {path.name} ({error.strerror}); close it if it's open"
                ) from None


# Finds where the outputs go: beside the .csv file named on the command line, so VENUS finds them even when the
# rest of the command line is wrong; the current folder if no .csv is named.
def output_folder(arguments: list[str]) -> Path:
    csv_files = [Path(argument) for argument in arguments if argument.lower().endswith(".csv")]
    return csv_files[0].resolve().parent if csv_files else Path.cwd()


# Writes venus_status.txt as a one-column table, "Status" then OK or ERROR: <reason>, which VENUS opens like a CSV.
def write_status(folder: Path, status: str) -> None:
    with (folder / STATUS_FILE).open("w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows([["Status"], [status]])


# Builds both worklists beside input.csv; always ends with venus_status.txt: OK, or ERROR: <reason> and no worklist.
def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    folder = output_folder(arguments)
    try:
        remove_outputs(folder)
        args = parse_arguments(arguments)
        config = load_config(args.config)
        rows = build_worklist(read_input(args.input, config), args.barcode.strip(), config)
        write_csv(folder / WORKLIST_FILE, sorted(rows, key=run_order))
        write_csv(folder / BY_SAMPLE_FILE, sorted(rows, key=sample_order))
        status = "OK"
    except WorklistError as error:
        status = f"ERROR: {error}"
    except Exception as error:  # any other failure must still reach VENUS as a refusal, never as silence
        status = f"ERROR: unexpected {type(error).__name__}: {error}"
    if status != "OK":
        with contextlib.suppress(WorklistError):  # a locked file is already named in the status
            remove_outputs(folder)
    print(status)
    try:
        write_status(folder, status)
    except OSError:
        return 1
    return 0 if status == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
