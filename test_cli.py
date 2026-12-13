import json,os,pathlib,subprocess,tempfile,unittest
from unittest.mock import patch

import cli
from remote_worker import sha
HERE=pathlib.Path(__file__).resolve().parent;PYTHON=HERE/'.venv/Scripts/python.exe';CLI=HERE/'cli.py'
PROJECT=HERE.parent/'projects/olympus_local_pilot'

class WindowsCLI(unittest.TestCase):
    def test_completed_resume_verifies_mp4_without_reopening_pipeline(self):
        with tempfile.TemporaryDirectory(prefix='sl-video-resume-') as tmp:
            root=pathlib.Path(tmp)/'completed'
            root.mkdir()
            video=root/'video.mp4'
            video.write_bytes(b'fixture')
            cli.save(root/'brief.json',{})
            cli.save(root/'status.json',{'status':'completed'})
            cli.save(root/'result.json',{'file':str(video),'sha256':sha(video)})
            with patch('sys.argv',[str(CLI),'resume','--project',tmp,'--run-id',root.name]), \
                 patch('cli.execute') as execute, patch('builtins.print'):
                self.assertEqual(cli.main(),0)
                video.write_bytes(b'changed')
                with self.assertRaises(cli.StageBlocked):
                    cli.main()
            execute.assert_not_called()

    def test_interactive_brief_settings_and_confirmation(self):
        from PIL import Image
        with tempfile.TemporaryDirectory(prefix='sl-video-tty-') as tmp:
            project=pathlib.Path(tmp)
            Image.new('RGB',(90,160)).save(project/'ref.png')
            script=cli.Script.model_validate(cli.read(PROJECT/'offline_script.json'))
            inputs=['Первая строка.', 'Вторая строка.', '/end', '15 секунд', 'auto', 'Klenov',
                    'auto', 'ru', 'авто', 'auto', 'comfy', 'missing', 'ref', 'My Voice.wav', 'unknown', 'codex', '9', '0', '']
            with patch('sys.argv',[str(CLI),'run','--project',tmp,'--run-id','interactive']), \
                 patch('sys.stdin.isatty',return_value=True), patch('builtins.input',side_effect=inputs), \
                 patch('cli.produce_plan',side_effect=lambda root,brief,sources,endpoints:(brief,script)), \
                 patch('cli.execute',return_value=0) as execute, patch('builtins.print'):
                self.assertEqual(cli.main(),0)
            root=project/'interactive'
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[0],root)
            brief=cli.read(root/'brief.json')
            self.assertEqual(brief['voice_reference'],'My Voice.wav')
            self.assertEqual(brief['assembly'],'comfy')
            self.assertEqual(brief['aspect'],'9:16')
            self.assertEqual(brief['duration'],'15s')
            self.assertEqual(brief['idea'],'Первая строка.\nВторая строка.')
            self.assertEqual((brief['qa_backend'],brief['imagegen_limit']),('codex',0))
            self.assertEqual((brief['style'],brief['voice'],brief['width'],brief['height']),('auto','klenov',432,768))

    def test_contracts_and_cmd_utf8(self):
        with tempfile.TemporaryDirectory(prefix='sl-video-cli-') as tmp:
            root=pathlib.Path(tmp)
            common=[str(PYTHON),str(CLI),'plan','--project',str(root),'--non-interactive','--config',str(PROJECT/'project.json')]
            env={**os.environ,'PYTHONIOENCODING':'utf-8'}
            def run(args):return subprocess.run(args,input='',capture_output=True,text=True,encoding='utf-8',timeout=15,env=env)
            result=run(common)
            self.assertEqual(result.returncode,2);self.assertIn('--brief-file',result.stderr)
            result=run(common+['--brief-file',str(PROJECT/'idea.txt'),'--brief-stdin'])
            self.assertEqual(result.returncode,2)
            result=run(common+['--brief-file',str(PROJECT/'idea.txt'),'--voice','nonexistent'])
            self.assertEqual(result.returncode,2);self.assertIn('ID',result.stderr)
            result=run(common+['--brief-file',str(PROJECT/'idea.txt'),'--aspect','4:3'])
            self.assertEqual(result.returncode,2)
            args=common+['--brief-stdin','--script-file',str(PROJECT/'offline_script.json'),'--run-id','cmd_utf8']
            command=subprocess.list2cmdline(args)+' < '+subprocess.list2cmdline([str(PROJECT/'idea.txt')])
            result=run(['cmd.exe','/d','/c',command])
            self.assertEqual(result.returncode,0,result.stderr)
            brief=json.loads((root/'cmd_utf8/brief.json').read_text(encoding='utf-8'))
            self.assertEqual(brief['idea'],(PROJECT/'idea.txt').read_text(encoding='utf-8').strip())

if __name__=='__main__':unittest.main(verbosity=2)
