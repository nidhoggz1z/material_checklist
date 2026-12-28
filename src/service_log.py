"""Application-only UTF-8 daily logs; never capture HTTP bodies or provider logs."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sys
from time import perf_counter
from pydantic import ValidationError as SchemaValidationError

BEIJING = timezone(timedelta(hours=8))
DEFAULT_LOG_DIR = Path(__file__).resolve().parent / 'log'
logger = logging.getLogger('material_service')
LOGGERS = (logger, logging.getLogger('task_files'), logging.getLogger('task_worker'))
log_context = ContextVar('task_log_context', default={})


class ValidationIssue(ValueError):
    """A static validation code and safe structural facts, never input values."""
    def __init__(self, code, **details):
        super().__init__(code)
        self.code = code
        self.details = details


def require_type(value, expected_type, field):
    if not isinstance(value, expected_type):
        raise ValidationIssue('FIELD_TYPE', field=field,
                              expected_type=expected_type.__name__, actual_type=type(value).__name__)


def require_fields(value, expected, field):
    require_type(value, dict, field)
    if set(value) != expected:
        # Unexpected keys can themselves contain private text. Only count them.
        raise ValidationIssue('FIELDS_MISMATCH', field=field,
                              missing_fields=sorted(expected - set(value)),
                              unexpected_field_count=len(set(value) - expected))


def diagnostic_details(error, content=None):
    """Inspect safe error metadata, including causes hidden by public wrappers."""
    details = {'error_type': type(error).__name__}
    current, root, seen = error, error, set()
    while current is not None and id(current) not in seen:
        root = current
        seen.add(id(current))
        if isinstance(current, ValidationIssue):
            details.update(validation=current.code, **current.details)
        elif isinstance(current, json.JSONDecodeError):
            details.update(validation='JSON_PARSE', json_line=current.lineno,
                           json_column=current.colno, json_position=current.pos)
        elif isinstance(current, SchemaValidationError):
            errors = current.errors(include_input=False, include_context=False, include_url=False)
            details.update(validation='SCHEMA_VALIDATION', schema_error_count=len(errors),
                           schema_error_types=sorted({item['type'] for item in errors}))
        trace = current.__traceback__
        if trace is not None:
            while trace.tb_next is not None:
                trace = trace.tb_next
            details.update(error_file=Path(trace.tb_frame.f_code.co_filename).name,
                           error_function=trace.tb_frame.f_code.co_name, error_line=trace.tb_lineno)
        if isinstance(current, OSError) and isinstance(current.errno, int):
            details['os_errno'] = current.errno
        current = current.__cause__ or current.__context__
    if 'validation' not in details:
        if isinstance(root, KeyError):
            details['validation'] = 'FIELD_MISSING'
        elif isinstance(root, TypeError):
            details['validation'] = 'FIELD_TYPE'
        elif isinstance(root, ValueError):
            details['validation'] = 'VALIDATION_ERROR'
        elif isinstance(root, OSError):
            details['validation'] = 'IO_ERROR'
        else:
            details['validation'] = 'EXCEPTION'
    if content is not None:
        text = content.lstrip()
        details.update(response_chars=len(content), markdown_fence=text.startswith('```'),
                       thinking_prefix=text.startswith('<think>'))
    return details


class BeijingFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, BEIJING).isoformat(sep=' ', timespec='milliseconds')


class DailyLogHandler(logging.FileHandler):
    """Append to YYYY-MM-DD.txt, switching on the first event of each Beijing day."""
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        filename = self.directory / (datetime.now(BEIJING).strftime('%Y-%m-%d') + '.txt')
        super().__init__(filename, mode='a', encoding='utf-8', delay=True, errors='backslashreplace')
        self.setFormatter(BeijingFormatter('%(asctime)s %(levelname)s %(message)s'))

    def emit(self, record):
        try:
            filename = self.directory / (datetime.fromtimestamp(record.created, BEIJING).strftime('%Y-%m-%d') + '.txt')
            if str(filename) != self.baseFilename:
                if self.stream is not None:
                    self.stream.close()
                    self.stream = None
                self.baseFilename = str(filename)
            if self.stream is None:
                self.directory.mkdir(parents=True, exist_ok=True)
            super().emit(record)
        except Exception:
            self.handleError(record)

    def handleError(self, record):
        # File permissions/disk failures must not turn successful business work into errors.
        try:
            sys.stderr.write('日志文件写入失败，转至控制台：' + self.format(record) + '\n')
        except (OSError, UnicodeError):
            pass

    def close(self):
        try:
            super().close()
        except (OSError, UnicodeError):
            # FileHandler still closes/removes the stream in its finally blocks.
            pass


@contextmanager
def daily_logging(directory=None):
    directory = Path(directory if directory is not None else DEFAULT_LOG_DIR).resolve()
    if any(isinstance(h, DailyLogHandler) and h.directory == directory for h in logger.handlers):
        yield
        return
    handler = DailyLogHandler(directory)
    levels = [item.level for item in LOGGERS]
    for item in LOGGERS:
        item.addHandler(handler)
        item.setLevel(logging.INFO)
    try:
        yield
    finally:
        for item, level in zip(LOGGERS, levels):
            item.removeHandler(handler)
            item.setLevel(level)
        handler.close()


def event(message, identity=None, *, level=logging.INFO, **details):
    """Only explicitly chosen IDs and summary fields enter logs. Escape line breaks."""
    fields = dict(log_context.get())
    fields.update({key: identity[key] for key in ('bsnEvtId', 'taskId', 'generationId')
                   if isinstance(identity, dict) and key in identity})
    fields.update(details)
    values = ' '.join(f'{key}={json.dumps(value[:512] if isinstance(value, str) else value, ensure_ascii=False)}'
                      for key, value in fields.items())
    logger.log(level, '%s%s', message, ' ' + values if values else '')


class RequestLogMiddleware:
    """Observe status and total response time without consuming bodies or streams."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        started, status, error_type = perf_counter(), 500, None

        async def observed_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
            await send(message)

        try:
            await self.app(scope, receive, observed_send)
        except BaseException as error:
            error_type = type(error).__name__
            raise
        finally:
            route = scope.get('route')
            summary = dict(method=scope['method'], path=getattr(route, 'path', '<unmatched>'),
                           status=status, duration_ms=round((perf_counter() - started) * 1000, 2))
            if error_type:
                summary['error_type'] = error_type
            event('HTTP请求', scope.get('log_identity'),
                  level=logging.ERROR if status >= 500 else logging.WARNING if status >= 400 else logging.INFO,
                  **summary)
