"""The ``restore-from-backup`` drill (issues #59 and #201).

Proves that a ledger comes back from an encrypted backup with the exact same
derived operational state. The drill copies a ledger into a fresh scratch directory,
verifies its hash chain, backs it up with a key made for the drill, restores that
backup, then rebuilds *both* ledgers into two further scratch directories and
asserts every derived read-model file is byte-identical between them. The owner's
own key is never needed.

A corrupt ledger (a tampered byte) surfaces as a
:class:`~windbreak.ledger.store.ChainIntegrityError` from ``verify_chain``,
which the drill turns into a :class:`~windbreak.drills.framework.DrillFailedError`
carrying the offending ``sequence_number`` -- never a silently-passed corrupt
restore. The drill runs the same :mod:`windbreak.ledger.backup` code the bot and
``windbreak restore-backup`` do; it has no backup logic of its own.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, ClassVar, cast

from windbreak.drills.framework import Drill, DrillFailedError, DrillPreconditionError
from windbreak.ledger.backup import (
    BackupError,
    make_key,
    restore_backup,
    write_backup,
)
from windbreak.ledger.rebuild import rebuild
from windbreak.ledger.store import ChainIntegrityError, SqliteLedgerStore

if TYPE_CHECKING:
    from pathlib import Path

    from windbreak.drills.context import DrillContext

#: The filename the backup ledger is read from under ``ctx.fixture_dir``.
_LEDGER_DB_FILENAME = "ledger.db"


class RestoreFromBackupDrill(Drill):
    """Restore the ledger from a backup and prove derived state is identical."""

    name: ClassVar[str] = "restore-from-backup"

    def check_preconditions(self, ctx: object) -> None:
        """Verify the ledger fixture exists before backing it up.

        Args:
            ctx: The :class:`~windbreak.drills.context.DrillContext` to inspect.

        Raises:
            DrillPreconditionError: If the backup ledger fixture is absent.
        """
        context = cast("DrillContext", ctx)
        backup = context.fixture_dir / _LEDGER_DB_FILENAME
        if not backup.exists():
            raise DrillPreconditionError(
                f"restore-from-backup requires a backup ledger at {backup}"
            )

    def execute(self, ctx: object) -> dict[str, object]:
        """Back the ledger up, restore it, and diff the rebuilt state.

        Args:
            ctx: The :class:`~windbreak.drills.context.DrillContext` to run
                against.

        Returns:
            Evidence recording the byte-identical read-model comparison.

        Raises:
            DrillFailedError: If the backup's chain is broken (carrying the offending
                ``sequence_number``), it can't be backed up or restored, or the
                rebuilt read models diverge.
        """
        context = cast("DrillContext", ctx)
        ledger = context.tmp_dir_factory() / _LEDGER_DB_FILENAME
        shutil.copy2(context.fixture_dir / _LEDGER_DB_FILENAME, ledger)
        self._verify_chain(ledger)
        restored = self._back_up_and_restore(
            ledger, context.tmp_dir_factory(), now_epoch_s=context.clock()
        )
        original_models = context.tmp_dir_factory()
        restored_models = context.tmp_dir_factory()
        rebuild(ledger, original_models)
        rebuild(restored, restored_models)
        return self._diff_read_models(original_models, restored_models)

    def teardown(self, ctx: object) -> None:
        """No teardown: the drill only writes into caller-owned scratch dirs.

        Args:
            ctx: The :class:`~windbreak.drills.context.DrillContext` (unused).
        """
        del ctx

    def _back_up_and_restore(
        self, ledger: Path, folder: Path, *, now_epoch_s: int
    ) -> Path:
        """Lock a ledger into a backup with a throwaway key, and open it again.

        Args:
            ledger: The ledger to back up.
            folder: An empty scratch folder for the key, the backup and the result.
            now_epoch_s: The current time.

        Returns:
            The restored ledger.

        Raises:
            DrillFailedError: If either step fails.
        """
        key_file = folder / "drill.key"
        restored = folder / _LEDGER_DB_FILENAME
        try:
            backup = write_backup(
                ledger, folder, make_key(key_file), now_epoch_s=now_epoch_s
            )
            restore_backup(backup.path, key_file, restored)
        except BackupError as error:
            raise DrillFailedError({"restored": False, "why": str(error)}) from error
        return restored

    def _verify_chain(self, ledger_path: Path) -> None:
        """Verify a ledger's hash chain, failing the drill on tamper.

        Args:
            ledger_path: The ledger database to verify.

        Raises:
            DrillFailedError: If verification finds a broken chain, carrying the
                offending ``sequence_number``.
        """
        store = SqliteLedgerStore(ledger_path)
        try:
            store.verify_chain()
        except ChainIntegrityError as error:
            raise DrillFailedError(
                {
                    "restored_chain_valid": False,
                    "sequence_number": error.sequence_number,
                }
            ) from error
        finally:
            store.close()

    def _diff_read_models(
        self, original_models: Path, restored_models: Path
    ) -> dict[str, object]:
        """Assert every rebuilt read-model file is byte-identical across dirs.

        Args:
            original_models: The directory the original ledger rebuilt into.
            restored_models: The directory the restored copy rebuilt into.

        Returns:
            Evidence naming the compared files and confirming identity.

        Raises:
            DrillFailedError: If any read-model file differs between the two dirs.
        """
        filenames = sorted(path.name for path in original_models.glob("*.json"))
        mismatches = [
            name
            for name in filenames
            if (original_models / name).read_bytes()
            != (restored_models / name).read_bytes()
        ]
        if mismatches:
            raise DrillFailedError(
                {"read_models_identical": False, "diverging_files": mismatches}
            )
        return {
            "read_models_identical": True,
            "compared_files": len(filenames),
        }
