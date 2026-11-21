import argparse


def arguments(parser):
    """Return argument descriptors for one parser, excluding help and subcommands.

    Each descriptor uses the argparse destination as its name. Claim arguments
    also identify the environment variable that can supply the token.
    """
    result = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue
        item = {
            "name": action.dest,
            "flags": action.option_strings,
            "required": action.required and action.nargs != "?",
            "nargs": 1 if action.nargs is None else action.nargs,
            "type": "boolean" if action.nargs == 0 else (action.type or str).__name__,
        }
        if action.help:
            item["help"] = action.help
        if action.choices is not None:
            item["choices"] = list(action.choices)
        if action.default not in (None, argparse.SUPPRESS):
            item["default"] = action.default
        if action.dest == "claim":
            item["env"] = "TASKBOARD_CLAIM"
            if parser.get_default("requires_claim"):
                item["required_unless_env"] = "TASKBOARD_CLAIM"
        result.append(item)
    return result


def command_catalog(parser):
    """Return the JSON-ready command catalog derived from the root CLI parser.

    Global options and each subcommand's options have separate entries.
    Exclusive groups refer to arguments by their destination names.
    """
    commands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    return {
        "global_arguments": arguments(parser),
        "exclusive_groups": exclusive_groups(parser),
        "commands": {
            name: {
                "description": sub.description,
                "arguments": arguments(sub),
                "exclusive_groups": exclusive_groups(sub),
            }
            for name, sub in commands.choices.items()
        },
    }


def exclusive_groups(parser):
    return [
        {"required": group.required, "members": [action.dest for action in group._group_actions]}
        for group in parser._mutually_exclusive_groups
    ]
