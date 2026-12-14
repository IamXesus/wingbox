from pathlib import Path
import tempfile
import unittest

from scripts.build_code_graph import Ok, build_graph
from scripts.lang.csharp import parse_csharp_treesitter
from scripts.lang.csharp.parser import declared_csharp_types


class CSharpNavigationTests(unittest.TestCase):
    def edges(self, files):
        with tempfile.TemporaryDirectory() as directory:
            results = []
            for name, text in files.items():
                path = Path(directory, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
                if path.suffix == '.cs':
                    results.append(parse_csharp_treesitter(str(path), text, 'sample', path.stat().st_mtime))
            graph = build_graph(results, directory)
            self.assertIsInstance(graph, Ok)
            return {(e['source'], e['target']) for e in graph.value.edges if e['type'] == 'IMPORTS'}

    def test_member_names_are_not_types(self):
        """/* REQ-CSHARP-013: Namespace and member names do not import same-named types. */"""
        self.assertEqual(self.edges({
            'Types.cs': 'namespace Lib.Tools; class Tools {} class Run {} class Item {}',
            'Api.cs': 'using Lib.Tools; namespace Api; class X { int Item {get;} void Run() => this.Run(); }',
        }), set())

    def test_nested(self):
        """/* REQ-CSHARP-014: Nested types have qualified identities and resolve through their owner. */"""
        text = 'namespace Lib; class Outer { record Inner { enum Flags { A } } struct S {} interface I {} }'
        self.assertEqual(declared_csharp_types(text), ('Lib.Outer', 'Lib.Outer.Inner', 'Lib.Outer.Inner.Flags',
                                                      'Lib.Outer.S', 'Lib.Outer.I'))
        self.assertEqual(self.edges({'Lib.cs': text, 'Use.cs': 'using Lib; class X { Outer.Inner value; }'}),
                         {('Use', 'Lib')})

    def test_project_usings(self):
        """/* REQ-CSHARP-015: Qualified references and project and props usings resolve only in scope. */"""
        self.assertEqual(self.edges({
            'App/App.csproj': '<Project><ItemGroup><Using Include="Demo.Shared"/></ItemGroup></Project>',
            'App/Directory.Build.props': '<Project><ItemGroup><Using Include="Demo.Time"/></ItemGroup></Project>',
            'Other/Other.csproj': '<Project/>',
            'Money.cs': 'namespace Demo.Domain; record Money(int Value);',
            'Clock.cs': 'namespace Demo.Shared; class Clock { public static int Now() => 0; }',
            'Day.cs': 'namespace Demo.Time; class Day {}',
            'App/Api.cs': 'namespace Api; class X { Demo.Domain.Money Price; Day d; int Ts() => Clock.Now(); }',
            'Other/Use.cs': 'class Y { Clock c; Day d; }',
        }), {('App/Api', 'Money'), ('App/Api', 'Clock'), ('App/Api', 'Day')})

    def test_web_sdk(self):
        """/* REQ-CSHARP-022: Only Web SDK projects with implicit usings see DI extensions by default. */"""
        self.assertEqual(self.edges({
            'Directory.Build.props': '<Project><PropertyGroup><ImplicitUsings>enable</ImplicitUsings></PropertyGroup></Project>',
            'Web/Web.csproj': '<Project Sdk="Microsoft.NET.Sdk.Web"/>',
            'Lib/Lib.csproj': '<Project Sdk="Microsoft.NET.Sdk"/>',
            'Ext.cs': 'namespace Microsoft.Extensions.DependencyInjection; static class E { public static void Register(this Host h) {} }',
            'Web/Program.cs': 'builder.Register();',
            'Lib/Program.cs': 'builder.Register();',
        }), {('Web/Program', 'Ext')})

    def test_extensions(self):
        """/* REQ-CSHARP-016: Extension calls depend on the declaring file only in visible namespaces. */"""
        self.assertEqual(self.edges({
            'Ext.cs': 'namespace App; static class Helpers { public static void Start(this string s) {} }',
            'Use.cs': 'using App; class X { void Go(string s) => s.Start(); }',
            'Hidden.cs': 'class Y { void Go(string s) => s.Start(); }',
        }), {('Use', 'Ext')})


class CSharpGraphTests(unittest.TestCase):
    def setUp(self):
        from tests.test_graph_update import _build, _write
        from tests.test_overview import code_graph_search
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name).resolve()
        _write(self.root, {
            'IService.cs': 'namespace Demo;\ninterface IService {\n int Get();\n}\n',
            'Service.cs': 'namespace Demo;\nclass Service : IService {\n public int Get() {\n  return 42;\n }\n int Prop => 1;\n}\n',
            'User.cs': 'namespace Demo;\nclass User {\n int Run(IService service) => service.Get();\n}\n',
        })
        self.assertEqual(_build(self.root), 0)
        self.search = code_graph_search
        self.graph = self.search.CodeGraph()
        self.assertIsInstance(self.graph.load(str(self.root / '.wingbox/index.sexp'), str(self.root)),
                              self.search.MapLoadOk)

    def test_positions(self):
        """/* REQ-CSHARP-017: Interface calls and method declarations have exact locations. */"""
        self.assertEqual([(e.name, e.line) for e in self.graph.entities['IService'] if e.kind == 'fn'],
                         [('IService.Get', 3)])
        self.assertEqual([(e.name, e.line) for e in self.graph.entities['Service'] if e.kind == 'fn'],
                         [('Service.Get', 3)])
        for name in ('IService.Get', 'Get'):
            answer = self.search.usages_answer(self.graph, name)
            self.assertEqual(answer.line, 3)
            self.assertEqual([(s.file, s.line, s.column, s.kind) for s in answer.sites], [('User.cs', 3, 39, 'call')])
        types = self.search.usages_answer(self.graph, 'IService')
        self.assertIn(('User.cs', 3, 10, 'type'), [(s.file, s.line, s.column, s.kind) for s in types.sites])
        changed = self.search._diff_functions(self.graph, {'Service.cs': [(4, 4)]})
        self.assertEqual([x[0] for x in changed], ['Service::Service.Get'])
        self.assertEqual(changed[0][1].end_line, 5)

    def test_focused(self):
        """/* REQ-CSHARP-023: The CLI resolves a bare method shared by a contract and its implementation. */"""
        import contextlib
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.search.main(['usages', 'Get', '--map', str(self.root / '.wingbox/index.sexp'), '--root', str(self.root)])
        self.assertIn('User.cs call 3:39', output.getvalue())

    def test_overloads(self):
        """/* REQ-CSHARP-025: Signature queries separate overloads and flag uncertain arguments. */"""
        from tests.test_graph_update import _build
        (self.root / 'IService.cs').write_text(
            'namespace Demo;\ninterface IService {\n int Get();\n int Get(int n);\n int Get(string s);\n}\n')
        (self.root / 'User.cs').write_text(
            'namespace Demo; class User { void Run(IService service, int code) {\n'
            ' service.Get();\n service.Get(3);\n service.Get("a");\n service.Get(code);\n} }')
        self.assertEqual(_build(self.root), 0)
        self.graph.load(str(self.root / '.wingbox/index.sexp'), str(self.root))
        self.assertEqual([s.line for s in self.search.usages_answer(self.graph, 'IService.Get').sites], [2, 3, 4, 5])
        for signature, line, sites in [
            ('()', 3, [(2, 'call')]),
            ('(int)', 4, [(3, 'call'), (5, 'unresolved-call')]),
            ('(string)', 5, [(4, 'call'), (5, 'unresolved-call')]),
        ]:
            with self.subTest(signature=signature):
                answer = self.search.usages_answer(self.graph, 'IService.Get' + signature)
                self.assertEqual(answer.line, line)
                self.assertEqual([(s.line, s.kind) for s in answer.sites], sites)
        self.assertIsInstance(self.search.usages_answer(self.graph, 'IService.Get(bool)'),
                              self.search.usages_forms.UsagesMissing)

    def test_mock(self):
        """/* REQ-CSHARP-024: A Moq verification calls the interface of the mock, not another same-name method. */"""
        from tests.test_graph_update import _build
        (self.root / 'Check.cs').write_text('using Moq; namespace Demo; class Check { Mock<IService> mock; '
                                           'void Test() => mock.Verify(x => x.Get()); }')
        self.assertEqual(_build(self.root), 0)
        self.graph.load(str(self.root / '.wingbox/index.sexp'), str(self.root))
        answer = self.search.usages_answer(self.graph, 'IService.Get')
        self.assertIn(('Check.cs', 'call'), [(s.file, s.kind) for s in answer.sites])

    def test_impact(self):
        """/* REQ-CSHARP-018: Impact distinguishes consumers reached via implemented interfaces. */"""
        rows = self.search._impact_rows(self.graph, 'Service', 2)
        self.assertEqual([(row.module, row.basis) for row in rows[0]], [('User', 'implements-interface')])

    def test_update(self):
        """/* REQ-CSHARP-019: Patching a method body publishes the same indexes as a clean build. */"""
        from tests.test_graph_update import _build, _published, graph_update
        path = self.root / 'Service.cs'
        path.write_text(path.read_text().replace('42', '43'))
        result = graph_update.update_graph(str(self.root), ['Service.cs'], str(self.root / '.wingbox/graph-fragments.json'))
        self.assertIsInstance(result, graph_update.Updated)
        patched = _published(self.root)
        self.assertEqual(_build(self.root, '--full'), 0)
        self.assertEqual(patched, _published(self.root))


class CSharpArchitectureTests(unittest.TestCase):
    def test_interfaces(self):
        """/* REQ-CSHARP-020: Application contracts are not presentation folders in .NET. */"""
        from scripts.architecture.plan import DEFAULT_SETTINGS, Part, layer_folders, load_library
        files = ('Application/Common/Interfaces/IService.cs', 'Web/Program.cs')
        folders, _ = layer_folders(load_library().style('onion-clean'), Part('.', (), files, files), DEFAULT_SETTINGS)
        self.assertEqual({f.folder: f.layer for f in folders}, {'Application': 'application', 'Web': 'interface'})

    def test_report(self):
        """/* REQ-CSHARP-021: A pair breaking one rule on two edge kinds appears once. */"""
        from tests.test_overview import _write_project, code_graph_search, overview
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            index = _write_project(root)
            index.write_text(index.read_text() + '(data-flow m2 m3 :validation-module)\n')
            graph = code_graph_search.CodeGraph()
            self.assertIsInstance(graph.load(str(index), str(root)), code_graph_search.MapLoadOk)
            view = overview.build_overview(graph, code_graph_search, 'sample')
            self.assertEqual([(v.source, v.target) for v in view.violations], [('shop/domain/order', 'shop/db/order_repo')])
