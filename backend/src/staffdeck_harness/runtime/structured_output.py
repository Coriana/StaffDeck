"""Runtime-owned structured output validation and bounded model correction.

Domain modules supply schemas/validators and fallback decisions. Transports
supply model calls. This policy never executes or replays a business operation.
"""
import json
import re
from copy import deepcopy


class StructuredOutputError(ValueError):
    pass


def parse_json_object(text):
    text = (text or '').strip()
    if not text:
        raise ValueError('empty model output')
    match = re.search(r'```(?:json)?\s*(.*?)```', text, re.DOTALL | re.IGNORECASE)
    candidate = match.group(1) if match else text
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise
        value = json.loads(text[start:end+1])
    if not isinstance(value, dict):
        raise ValueError('model output is not a JSON object')
    return value


def generate_structured(call, payload, validate, *, phase, max_repairs=1, trace=None):
    """Only validation failures are repairable; transport/auth/cancellation propagate."""
    current = deepcopy(payload)
    for attempt in range(max_repairs + 1):
        raw = call(current, attempt)
        try:
            return validate(parse_json_object(raw))
        except ValueError as exc:
            if attempt >= max_repairs:
                raise StructuredOutputError(f'{phase} structured output repair exhausted: {exc}') from exc
            current = deepcopy(payload)
            current['_schema_repair'] = {
                'attempt': attempt+1, 'max_attempts': max_repairs,
                'previous_output': str(raw)[:2000], 'validation_errors': [str(exc)[:1500]],
                'instruction': (
                    'Repair only the structured output. Follow the schema and use double-quoted '
                    'JSON strings, never bare identifiers or Python literals. Do not repeat actions.'
                ),
            }
            if trace:
                trace('runtime_structured_repair', {'phase':phase, 'attempt':attempt+1, 'max_attempts':max_repairs})


class SubmissionRecovery:
    """SOP result protocol failures are separate from business capability recovery."""
    def __init__(self, max_failures=3):
        self.max_failures = max_failures
        self.failures = 0
        self.pending = None

    def observe(self, result, *, schema, allowed_next_steps):
        if result.success:
            self.pending = None
            return None
        cause = (result.error or {}).get('code')
        # A bad transition can follow a successful action. Count it toward the same
        # repair budget as invalid arguments, without replaying the business action.
        if cause not in ('INVALID_ARGUMENTS', 'INVALID_TRANSITION'):
            self.pending = None
            return None
        self.failures += 1
        self.pending = {'phase':'sop_result', 'schema':schema,
            'allowed_next_steps': sorted(allowed_next_steps), 'error':dict(result.error),
            'instruction': (
                'Repair only the step result. Use status completed, awaiting_user, handoff or failed. '
                'Include reply_fragment. Use a double-quoted next_step_id from allowed_next_steps '
                'or null at the end. Keep existing evidence and tool results. Do not repeat actions.'
            )}
        if self.failures >= self.max_failures:
            return {'code':'SOP_RESULT_REPAIR_EXHAUSTED', 'message':'Step validation failed. Review the saved results before continuing. Do not repeat the actions.',
                'details':{'phase':'sop_result','cause_code':cause,'attempts':self.failures,
                           'allowed_next_steps':sorted(allowed_next_steps or ())}}
        return None


def validate_schema(value, schema):
    from jsonschema import validate, ValidationError
    try:
        validate(value, schema)
    except ValidationError as exc:
        raise ValueError(exc.message) from exc
    return value


def repair_instruction(pending):
    if pending.get('phase') == 'sop_result':
        instruction = (
            'Repair only the JSON step result. Use a double-quoted string or null for next_step_id. '
            'Keep existing results. Do not repeat successful searches or tool calls.'
        )
    else:
        instruction = (
            'The previous tool call failed JSON or schema validation before execution. '
            'Correct the arguments and resubmit only that unexecuted request. '
            'Do not repeat accepted or successful actions.'
        )
    return instruction + '\n' + json.dumps(pending, ensure_ascii=False)


def schema_hint(schema):
    """Summarize the schema in one line so the model can correct the failed fields within the repair budget."""
    props = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    parts = []
    for name in required:
        spec = props.get(name) or {}
        enum = spec.get("enum")
        if enum:
            parts.append(f'{name}: one of {enum}')
        else:
            t = spec.get("type")
            if isinstance(t, list):
                t = "|".join(str(x) for x in t)
            parts.append(f"{name}:<{t or 'any'}>")
    example = {}
    for name in required:
        spec = props.get(name) or {}
        if spec.get("enum"):
            example[name] = spec["enum"][0]
        elif spec.get("type") == "string":
            example[name] = "completed" if name == "status" else ""
        elif spec.get("type") == "object":
            example[name] = {}
    optional = [k for k in props if k not in required]
    hint = f"required {required or 'None'}: {'; '.join(parts) or 'None'}"
    if optional:
        hint += f"; optional {optional}"
    if example:
        hint += "; use the following submission format: " + json.dumps(example, ensure_ascii=False)
    return hint


def validate_result(value, schema):
    from staffdeck_harness.contracts.invocation import ModuleResult
    try:
        return ModuleResult.ok(validate_schema(value, schema))
    except ValueError as exc:
        return ModuleResult.fail('INVALID_ARGUMENTS',
            'Return a complete JSON object. Enclose all strings, including next_step_id, in double quotes. '
            + str(exc) + ' | ' + schema_hint(schema))


def repair_candidate(result, receipt, *, tool, current=None, context=None):
    if (result.error or {}).get('code') == 'INVALID_ARGUMENTS' and receipt is None:
        return {'tool':tool, 'error':dict(result.error), **(context or {})}
    return None if current and current.get('tool') == tool else current
