"""Internal HTTP preparation worker; parent owns its hard execution deadline."""

import json
import sys
from pathlib import Path

from shop_voice.provider import InterpretationError
from shop_voice.supervision import publish_result
from shop_voice.web import _start_operation


def main():
    try:
        result = _start_operation(Path(sys.argv[1]), json.loads(sys.argv[2]))
    except InterpretationError as error:
        publish_result(error=str(error))
        print(str(error))
        raise SystemExit(1) from error
    except ValueError as error:
        publish_result(error=str(error))
        print(str(error))
        raise SystemExit(2) from error
    except Exception as error:
        publish_result(error=str(error))
        print(str(error))
        raise SystemExit(1) from error
    publish_result(result)
    print("\nRESULT_JSON=" + json.dumps(result))


if __name__ == "__main__":
    main()
