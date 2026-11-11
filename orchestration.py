"""Review-gated deterministic times + evidence-verified local semantic AI."""
import assistant_core
import ai_provider

ROUTE = 'validate -> rules -> local AI -> evidence verification -> review'


def extract_announcement(payload):
    """Run rules first; AI may supply missing semantic fields, never ISO times."""
    if not isinstance(payload, dict) or 'text' not in payload:
        raise ValueError('Extraction payload must be an object containing text')
    text = payload['text']
    source_url = payload.get('source_url', '')
    result = assistant_core.extract_announcement(text, source_url)
    result['trace'].insert(0, ROUTE)
    result['trace'].append('validate: input checked; rules: deterministic time evidence retained')
    try:
        if not text.strip():
            raise ai_provider.AIUnavailable('Empty text; AI not called')
        semantic = ai_provider.extract(text)
    except ai_provider.AIUnavailable as exc:
        result['warnings'].append('Rules fallback: ' + str(exc))
        result['trace'].append('local AI: unavailable/rejected -> rules fallback; evidence verification: rules only -> review')
    else:
        result['engine'] = 'ollama'
        for field in ('title', 'location'):
            conflicted = 'Conflicting/ambiguous: ' + field in result['warnings']
            if result[field] is None and semantic[field] is not None and not conflicted:
                result[field] = semantic[field]
                result['evidence'][field] = semantic['evidence'][field]
                result['warnings'] = [w for w in result['warnings'] if w != 'Missing: ' + field]
        result['warnings'].append('Local AI semantic suggestions require human review; times remain deterministic')
        result['trace'].append('local AI: successful /api/chat -> evidence verification: exact source spans -> review')
    result['requires_review'] = True
    return result
