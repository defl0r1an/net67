"""Подбор целого пресета. Временными запусками владеет один работник BlockCheck."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
import threading

from PyQt6.QtCore import QThread, pyqtSignal

from blockcheck import active_preset
from blockcheck.preset_scan import (
    QUICK_PRESETS, Candidate, ScanError, ScanReport, ScanStopped, compare_presets, ordered_builtins,
)
from blockcheck.preset_scan_sites import measure_sites, prepare_sites
from blockcheck.strategy_search.engine import ScanFatal
from blockcheck.strategy_search.environment import RealEnvironment
from settings.mode import ZAPRET2_MODE
from utils.atomic_text import read_preset_file_text
from utils.probe_gate import end_user_run, try_begin_exclusive_run

logger = logging.getLogger(__name__)


def _digest(source: str) -> str:
    # Текст из редактора приходит с LF, а на диске тот же пресет может лежать с CRLF.
    return hashlib.sha256(source.replace("\r\n", "\n").encode("utf-8")).hexdigest()


class PresetScan:
    """Состояние живёт дольше потока, чтобы вернуть обход из потока окна."""

    def __init__(self, *, presets, runtime, all_presets: bool):
        self._presets = presets
        self._runtime = runtime
        self._all = all_presets
        self._stop = threading.Event()
        self._env = None
        self._restore = False
        self._was_running = False
        self._selected = ""
        self.report: ScanReport | None = None
        self.error = ""

    def stop(self):
        self._stop.set()
        if self._env is not None:
            self._env.cancel_probes()

    @property
    def stopped(self):
        return self._stop.is_set()

    def _check_stop(self):
        if self.stopped:
            raise ScanStopped

    def _read(self, name):
        path = self._presets.get_preset_source_path_by_file_name(ZAPRET2_MODE, name)
        return read_preset_file_text(path)

    def _builtin(self, name):
        source = self._read(name)
        # Список мог устареть, если редактор успел сохранить изменённую копию.
        item = self._presets.get_preset_manifest_by_file_name(ZAPRET2_MODE, name)
        if item is None or item.storage_scope != "builtin":
            raise ValueError("Вместо встроенного пресета выбрана пользовательская копия")
        return source

    def _selected_name(self):
        # Обычный запрос активного пресета при пустой настройке сам выбирает первый.
        return self._presets.get_stored_source_preset_file_name(ZAPRET2_MODE)

    def _candidates(self, running):
        from winws_runtime.public import preset_probe_config

        manifests = self._presets.list_preset_manifests(ZAPRET2_MODE)
        result = []
        for item in ordered_builtins(manifests, self._selected):
            self._check_stop()
            if running and item.file_name.casefold() == self._selected.casefold():
                continue
            try:
                source = self._builtin(item.file_name)
                config = preset_probe_config(source)
            except (OSError, ValueError):
                logger.warning("Не удалось подготовить пресет %s", item.file_name, exc_info=True)
                continue
            if config:
                result.append(Candidate(item.file_name, item.name, _digest(source), config))
            if not self._all and len(result) == len(QUICK_PRESETS):
                break
        if not result:
            raise ScanError("Нет других встроенных пресетов для сравнения.")
        return result

    def choice_is_current(self) -> bool:
        """Пока человек смотрел итог, вместо встроенного файла могла появиться его изменённая копия."""
        if self.report is None or self.report.winner is None or self.stopped or self.error:
            return False
        winner = self.report.winner.candidate
        try:
            return (
                self._selected_name() == self._selected
                and _digest(self._builtin(winner.file_name)) == winner.digest
            )
        except (OSError, ValueError):
            return False
        except Exception:
            logger.exception("Не удалось сверить пресет перед выбором")
            return False

    @property
    def already_selected(self):
        return bool(self.report and self.report.winner and (
            self.report.winner.candidate.file_name.casefold() == self._selected.casefold()
        ))

    def restore(self) -> bool:
        """Пуск ставится в очередь из главного потока, в том числе при отмене и выходе."""
        if not self._restore:
            return False
        self._restore = False
        try:
            if self._runtime.start() is not False:
                return True
        except Exception:
            logger.exception("Не удалось вернуть обход после подбора пресета")
        self.error = "Не удалось снова запустить обход. Включите его на главной странице."
        return False

    def _shutdown(self, **kwargs):
        try:
            result = self._runtime.shutdown_sync_from_worker(**kwargs)
        except Exception:
            self.error = "Не удалось проверить остановку обхода. Проверьте его состояние на главной странице."
            raise
        # Если первая остановка не удалась, процесс мог завершиться на последней.
        self._restore = self._was_running and not result.still_running
        if kwargs["reason"] == "blockcheck_post_scan" and result.still_running:
            self.error = "Проверочный процесс не остановился. Проверьте состояние обхода."
        return result

    def _measure(self, prepared, candidate):
        self._check_stop()
        if candidate is None:
            return measure_sites(prepared, self._stop.is_set)
        session = self._env.start_session(candidate.config)
        try:
            start = session.start()
            self._check_stop()
            if not start.ok:
                logger.warning("Пресет %s не запустился: %s", candidate.file_name, start.output_tail)
                return None
            coverage = measure_sites(prepared, self._stop.is_set)
            if not session.alive():
                logger.warning("Движок завершился во время проверки %s", candidate.file_name)
                return None
            return coverage
        finally:
            if not session.stop():
                raise ScanError("Не удалось остановить пробный запуск. Подбор прерван.")
            self._env.sleep(self._env.strategy_pause_seconds())

    def _check_runtime(self):
        from winws_runtime.public import other_winws_running

        if self._runtime.transition_pipeline_in_progress() or self._runtime.is_strategy_scan_active():
            raise ScanError("Дождитесь окончания запуска, остановки или другого подбора.")
        running = self._runtime.is_running()
        snapshot = active_preset.current()
        if running:
            if snapshot is None or Path(snapshot[0].preset_path).name.casefold() != self._selected.casefold():
                raise ScanError("Запущенный пресет не совпадает с выбранным. Остановите обход и повторите.")
            if _digest(self._read(self._selected)) != _digest(snapshot[1].normalized_text):
                raise ScanError("Запущенный пресет изменился. Дождитесь применения правок.")
        elif snapshot is not None:
            raise ScanError("Дождитесь обновления состояния обхода и повторите подбор.")
        if other_winws_running(snapshot[0].pid if snapshot else None):
            raise ScanError("Обнаружен другой запущенный обход. Остановите его перед подбором.")
        return snapshot

    def _compare(self, progress):
        self._check_stop()
        progress("Готовим встроенные пресеты", 0, 0)
        self._selected = self._selected_name()
        snapshot = self._check_runtime()
        self._was_running = snapshot is not None
        candidates = self._candidates(self._was_running)
        progress("Получаем адреса всех сайтов BlockCheck", 0, len(candidates))
        prepared = prepare_sites(self._stop.is_set)
        current = None
        current_repeat = None
        if self._was_running:
            progress("Проверяем текущий пресет", 0, len(candidates))
            current = measure_sites(prepared, self._stop.is_set)
            if current.controls and not prepared.sites.covered_by(current):
                progress("Перепроверяем текущий пресет", 0, len(candidates))
                current_repeat = measure_sites(prepared, self._stop.is_set)
                if not current_repeat.controls:
                    raise ScanError("Контрольные сайты перестали отвечать. Проверьте сеть и повторите подбор.")

        def check_unchanged():
            self._check_stop()
            if self._selected_name() != self._selected or self._check_runtime() != snapshot:
                raise ScanError("За время проверки обход изменился. Запустите подбор заново.")

        def measure(candidate):
            self._check_stop()
            # Если обход выключен и всё открывается напрямую, не трогаем
            # ни движок, ни драйвер. Проверяем состояние перед первой остановкой.
            if self._env is None and (candidate is not None or self._was_running):
                check_unchanged()
                self._env = RealEnvironment(shutdown_sync=self._shutdown, log=logger.info)
                self._env.pre_cleanup()
            return self._measure(prepared, candidate)

        try:
            self.report = compare_presets(
                sites=prepared.sites,
                candidates=candidates,
                current=current,
                current_repeat=current_repeat,
                measure=measure,
                progress=progress,
            )
            if self._env is None:
                check_unchanged()
        finally:
            if self._env is not None:
                try:
                    progress("Завершаем проверку", len(candidates), len(candidates))
                finally:
                    self._env.post_cleanup()

    def run(self, progress):
        token = try_begin_exclusive_run("preset_scan")
        if token is None:
            self.error = "Уже идёт проверка сети. Дождитесь её завершения."
            return
        try:
            self._compare(progress)
        except ScanStopped:
            pass
        except (ScanError, ScanFatal) as exc:
            self.error = self.error or str(exc)
        except Exception:
            logger.exception("Сбой подбора пресета")
            self.error = self.error or "Не удалось провести подбор. Подробности в журнале."
        finally:
            end_user_run(token)


class PresetScanWorker(QThread):
    progress = pyqtSignal(str, int, int)

    def __init__(self, scan: PresetScan):
        super().__init__()
        self.scan = scan

    def stop(self):
        self.scan.stop()

    def run(self):
        self.scan.run(self.progress.emit)


class PresetChoiceCheckWorker(QThread):
    """Повторное чтение с диска при подтверждении не должно задерживать окно."""

    def __init__(self, scan: PresetScan):
        super().__init__()
        self.scan = scan
        self.valid = False

    def stop(self):
        self.scan.stop()

    def run(self):
        self.valid = self.scan.choice_is_current()
