"""Conservative intraprocedural Python result flow for behavioral repair."""

import ast


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_MUTATORS = {"add", "append", "extend", "insert", "setdefault", "update"}
_PARAMETER_MUTATION = object()
_VARIABLE_KEY = object()


def _imported_names(stmt):
    return (alias.asname or alias.name.partition(".")[0] for alias in stmt.names if alias.name != "*")


def _path(node):
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute) and (base := _path(node.value)):
        return (*base, node.attr)
    if isinstance(node, ast.Subscript) and (base := _path(node.value)):
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, (str, int, bytes)):
            return (*base, (node.slice.value,))
        if isinstance(node.slice, ast.Name):
            return (*base, (_VARIABLE_KEY, node.slice.id))
    return ()


def _join(*states):
    live = [state for state in states if state is not None]
    if not live:
        return None
    combined = {}
    for state in live:
        for path, sources in state.items():
            combined[path] = combined.get(path, frozenset()) | sources
    return combined


def _truth(node):
    try:
        return bool(ast.literal_eval(node))
    except (ValueError, TypeError, SyntaxError):
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            inner = _truth(node.operand)
            return None if inner is None else not inner
        return None


class _Flow:
    def __init__(self, calls):
        self.calls = calls
        self.used = set()

    def expressions(self, nodes, state, helpers):
        return frozenset().union(*(self.expression(node, state, helpers) for node in nodes))

    def expression(self, node, state, helpers):
        if node is None or isinstance(node, ast.Lambda):
            return frozenset()
        if path := _path(node):
            descendants = frozenset().union(*(value for key, value in state.items() if key[:len(path)] == path))
            descendants |= frozenset().union(*(state.get((part[1],), ()) for part in path
                                              if isinstance(part, tuple) and part[0] is _VARIABLE_KEY))
            for i in range(len(path), 0, -1):
                if path[:i] in state:
                    return descendants | state[path[:i]]
            return descendants
        if isinstance(node, ast.Call):
            args = [self.expression(arg, state, helpers) for arg in node.args]
            kwargs = {kw.arg: self.expression(kw.value, state, helpers) for kw in node.keywords}
            if node in self.calls:
                return frozenset({node})
            if isinstance(node.func, ast.Name) and node.func.id in helpers:
                helper = helpers[node.func.id]
                if helper is None:
                    return frozenset()
                locals_ = _locals(helper)
                local = {key: value for key, value in state.items() if key[0] not in locals_}
                positional = helper.args.posonlyargs + helper.args.args
                if (len(args) > len(positional) or any(isinstance(arg, ast.Starred) for arg in node.args)
                        or None in kwargs or helper.args.vararg or helper.args.kwarg):
                    return frozenset()
                for param, sources in zip(positional, args):
                    local[param.arg,] = sources
                for param in positional + helper.args.kwonlyargs:
                    if param.arg in kwargs:
                        local[param.arg,] = kwargs[param.arg]
                returned = set()
                self.block(helper.body, local, frozenset(), {**helpers, node.func.id: None}, returned, ())
                return frozenset(returned)
            return self.expression(node.func, state, helpers).union(*args, *kwargs.values())
        if isinstance(node, ast.NamedExpr):
            value = self.expression(node.value, state, helpers)
            self.store(node.target, value, state)
            return value
        if isinstance(node, ast.IfExp):
            truth = _truth(node.test)
            if truth is not None:
                return self.expression(node.body if truth else node.orelse, state, helpers)
            branches = self.expressions((node.body, node.orelse), dict(state), helpers)
            if ast.dump(node.body) == ast.dump(node.orelse):
                return branches
            return branches | self.expression(node.test, state, helpers)
        if isinstance(node, ast.BoolOp):
            result = frozenset()
            for value in node.values:
                result |= self.expression(value, state, helpers)
                truth = _truth(value)
                if truth is not None and truth == isinstance(node.op, ast.Or):
                    break
            return result
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            local = dict(state)
            inputs = frozenset()
            for generator in node.generators:
                inputs |= self.expression(generator.iter, local, helpers)
                if _truth(generator.iter) is False:
                    return inputs
                self.store(generator.target, inputs, local)
                for condition in generator.ifs:
                    if _truth(condition) is False:
                        return inputs
                    inputs |= self.expression(condition, local, helpers)
            output = (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)
            return inputs | self.expressions(output, local, helpers)
        return self.expressions(ast.iter_child_nodes(node), state, helpers)

    def store(self, target, value, state):
        if path := _path(target):
            if isinstance(target, ast.Name):
                for key in tuple(state):
                    for index, part in enumerate(key):
                        if part == (_VARIABLE_KEY, target.id) and key[:1] != path:
                            container = key[:index]
                            state[container] = state.get(container, frozenset()) | state.pop(key)
                            break
            for key in tuple(state):
                if key[:len(path)] == path:
                    del state[key]
            state[path] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.store(item.value if isinstance(item, ast.Starred) else item, value, state)
        elif isinstance(target, ast.Subscript) and (path := _path(target.value)):
            state[path] = state.get(path, frozenset()) | value

    def block(self, body, state, control, helpers, returned, external, loop=None):
        helpers = dict(helpers)
        for stmt in body:
            if state is None:
                break
            if isinstance(stmt, _FUNCTIONS):
                helpers[stmt.name] = stmt
                self.store(ast.Name(id=stmt.name), frozenset(), state)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for name in _imported_names(stmt):
                    helpers.pop(name, None)
                    self.store(ast.Name(id=name), frozenset(), state)
            elif isinstance(stmt, (ast.Return, ast.Raise)):
                if isinstance(stmt, ast.Return):
                    returned.update(control | self.expression(stmt.value, state, helpers))
                else:
                    self.used.update(control | self.expressions((stmt.exc, stmt.cause), state, helpers))
                self.effects(state, external)
                state = None
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                if stmt.value is None:
                    continue
                value = control | self.expression(stmt.value, state, helpers)
                targets = stmt.targets if isinstance(stmt, ast.Assign) else (stmt.target,)
                if isinstance(stmt, ast.AugAssign):
                    value |= self.expression(stmt.target, state, helpers)
                for target in targets:
                    if isinstance(target, ast.Subscript):
                        value |= self.expression(target.slice, state, helpers)
                    self.store(target, value, state)
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    self.store(target, frozenset(), state)
            elif isinstance(stmt, ast.If):
                truth = _truth(stmt.test)
                if truth is not None:
                    state = self.block(stmt.body if truth else stmt.orelse, state, control,
                                       helpers, returned, external, loop)
                    continue
                branch_control = control
                if [ast.dump(s) for s in stmt.body] != [ast.dump(s) for s in stmt.orelse]:
                    branch_control |= self.expression(stmt.test, state, helpers)
                left = self.block(stmt.body, dict(state), branch_control, helpers, returned, external, loop)
                right = self.block(stmt.orelse, dict(state), branch_control, helpers, returned, external, loop)
                state = _join(left, right)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                test = stmt.test if isinstance(stmt, ast.While) else stmt.iter
                truth = _truth(test)
                if truth is False:
                    state = self.block(stmt.orelse, state, control, helpers, returned, external, loop)
                    continue
                entry = state
                head = state
                breaks = []
                while True:
                    current = dict(head)
                    loop_control = control | self.expression(test, current, helpers)
                    if isinstance(stmt, (ast.For, ast.AsyncFor)):
                        self.store(stmt.target, loop_control, current)
                    continues = []
                    breaks = []
                    tail = self.block(stmt.body, current, loop_control, helpers, returned, external,
                                      (breaks, continues))
                    updated = _join(entry, head, tail, *continues)
                    if updated == head:
                        break
                    head = updated
                otherwise = None if isinstance(stmt, ast.While) and truth is True else self.block(
                    stmt.orelse, head, control, helpers, returned, external, loop,
                )
                state = _join(otherwise, *breaks)
            elif isinstance(stmt, (ast.Break, ast.Continue)):
                if loop is not None:
                    loop[isinstance(stmt, ast.Continue)].append(state)
                state = None
            elif isinstance(stmt, ast.Try):
                if stmt.finalbody:
                    return None
                normal = self.block(stmt.body, dict(state), control, helpers, returned, external, loop)
                if normal is not None:
                    normal = self.block(stmt.orelse, normal, control, helpers, returned, external, loop)
                handlers = []
                for handler in stmt.handlers:
                    caught = dict(state)
                    if handler.name:
                        self.store(ast.Name(id=handler.name), frozenset(), caught)
                    handlers.append(self.block(handler.body, caught, control, helpers, returned, external, loop))
                state = _join(normal, *handlers)
            elif isinstance(stmt, ast.Expr):
                value = stmt.value
                if isinstance(value, (ast.Yield, ast.YieldFrom)):
                    returned.update(control | self.expression(value.value, state, helpers))
                elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                      and value.func.attr == "clear" and not value.args and not value.keywords
                      and (path := _path(value.func.value))):
                    self.store(value.func.value, frozenset(), state)
                elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                      and value.func.attr in _MUTATORS and (path := _path(value.func.value))):
                    sources = control | self.expressions(
                        [*value.args, *(kw.value for kw in value.keywords)], state, helpers,
                    )
                    if len(path) == 1 and path[0] in external and path not in state:
                        state[(*path, _PARAMETER_MUTATION)] = sources
                    elif (*path, _PARAMETER_MUTATION) in state:
                        state[(*path, _PARAMETER_MUTATION)] |= sources
                    state[path] = state.get(path, frozenset()) | sources
            elif isinstance(stmt, ast.Assert):
                self.used.update(control | self.expressions((stmt.test, stmt.msg), state, helpers))
            elif not isinstance(stmt, (ast.Pass, ast.Global, ast.Nonlocal)):
                # Unmodeled control flow must not establish a live use.
                return None
        return state

    def effects(self, state, external):
        for path, sources in state.items():
            if path in external or (len(path) > 1 and path[0] in external):
                self.used.update(sources)


def _params(function):
    args = function.args
    return {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if arg}


def _scope_nodes(body):
    for node in body:
        yield node
        if not isinstance(node, (*_FUNCTIONS, ast.ClassDef, ast.Lambda)):
            yield from _scope_nodes(ast.iter_child_nodes(node))


def _locals(function):
    names = _params(function)
    for node in _scope_nodes(function.body):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(_imported_names(node))
    return names


def unused_provider_results(function, provider_calls):
    """Return the attributed call sites with no modeled flow to a caller effect."""
    calls = set(provider_calls)
    flow = _Flow(calls)
    returned = set()
    external = _params(function) | {
        (name,) for node in _scope_nodes(function.body) if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    }
    final = flow.block(function.body, {}, frozenset(), {}, returned, external)
    if final is not None:
        flow.effects(final, external)
    return sorted(calls - flow.used - returned, key=lambda call: (call.lineno, call.col_offset))
