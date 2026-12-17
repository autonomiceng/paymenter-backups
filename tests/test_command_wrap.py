"""Copyable commands show the exact command; detected diagnostics wrap within a narrow rail."""
import json
import os
import pathlib
import re
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PHP = os.environ.get('PAYMENTER_BACKUPS_TEST_PHP') or shutil.which('php')
COMMAND = '* * * * * /usr/bin/flock -n /private/scheduler.lock /usr/local/bin/php /opt/paymenter/scheduler.php >/dev/null 2>&1'

# Minimal framework stand-ins: Text records the HTML and attributes the page renders.
SCRIPT = r'''
namespace Filament\Support\Enums {
    enum FontFamily { case Mono; }
}
namespace Filament\Schemas\Components {
    final class Text {
        public array $attributes = [];
        private function __construct(public \Closure|string $content) {}
        public static function make(\Closure|string $content): static { return new static($content); }
        public function extraAttributes(array $attributes): static { $this->attributes = $attributes; return $this; }
        public function __call(string $name, array $arguments): static { return $this; }
    }
}
namespace Illuminate\Support {
    final class HtmlString { public function __construct(private string $value) {} public function __toString(): string { return $this->value; } }
}
namespace {
    function e($value) { return htmlspecialchars((string) $value, ENT_QUOTES, 'UTF-8'); }
    function request() { return new class { public function isSecure() { return true; } }; }
    require $argv[1] . '/extension/Backups/Admin/Pages/Concerns/BuildsCommands.php';
    final class CommandPage { use \Paymenter\Extensions\Others\Backups\Admin\Pages\Concerns\BuildsCommands { command as public; } }
    $text = (new CommandPage)->command($argv[2]);
    echo json_encode(['html' => (string) ($text->content)(), 'attributes' => $text->attributes], JSON_THROW_ON_ERROR);
}
'''


def declarations(style):
    return {name.strip(): value.strip() for name, _, value in
            (part.partition(':') for part in style.split(';') if part.strip())}


@unittest.skipUnless(PHP, 'PHP CLI required for the command block')
class CommandBlockWrap(unittest.TestCase):
    def render(self):
        result = subprocess.run([PHP, '-r', SCRIPT, str(ROOT), COMMAND],
                                capture_output=True, text=True, check=True, timeout=5)
        return json.loads(result.stdout)

    def test_command_block_shows_the_exact_command(self):
        rendered = self.render()
        span = re.fullmatch(r'<span style="([^"]*)">(.*?)</span><span class="backups-copy" aria-hidden="true"[^>]*>Copy</span>', rendered['html'], re.S)
        self.assertIsNotNone(span, rendered['html'])
        self.assertEqual(span[2], COMMAND.replace('&', '&amp;').replace('>', '&gt;'))
        # Consecutive spaces in a command keep their width only while the span preserves whitespace.
        self.assertEqual(declarations(span[1]).get('white-space'), 'pre-wrap', span[1])
        attributes = rendered['attributes']
        self.assertTrue(attributes['data-backups-command'])
        # The native copyable wrapper stays reachable from the keyboard.
        self.assertEqual(attributes['tabindex'], '0')

    def test_detected_job_command_wraps_in_the_diagnostics_rail(self):
        source = (ROOT / 'extension/Backups/Admin/Pages/Concerns/BuildsSettingsForm.php').read_text()
        # ui-r15: whitespace and wrapping live on the inner mono span, so the template's indentation stays out.
        line = re.search(r"Text::make\(new \\Illuminate\\Support\\HtmlString\('<span style=\"([^\"]*)\">' \. e\(\(string\) \$job\['command'\]\).*?->extraAttributes\(\[(.*?)\]\)", source, re.S)
        self.assertIsNotNone(line, 'detected job command row not found')
        self.assertEqual(declarations(line[1])['overflow-wrap'], 'anywhere')
        self.assertEqual(declarations(line[1])['white-space'], 'pre-wrap')
        self.assertIn('monospace', declarations(line[1])['font-family'])
        self.assertNotIn('white-space', re.search(r"'style' => '([^']*)'", line[2])[1])
        self.assertIn("'tabindex' => '0'", line[2])


if __name__ == '__main__':
    unittest.main()
