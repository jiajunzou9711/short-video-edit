"""Run with python3 -m unittest discover -s tests -v; no external services or publishing."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from PIL import ImageFont

spec = importlib.util.spec_from_file_location('pipeline', Path(__file__).resolve().parents[1] / 'daily-article-video/scripts/pipeline.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

def approved_titles(plan):
    plan['title_approval'] = {
        'cover_title': plan['cover_title'],
        'platform_titles': {platform: copy['title'] for platform, copy in plan['platforms'].items()},
    }
    return plan


class MediaTests(unittest.TestCase):
    def test_first_use_prepare_mocked_asr_and_cache(self):
        """First job with real FFmpeg and a mocked ASR boundary; the second prepare reuses the cached transcript."""
        with tempfile.TemporaryDirectory(prefix='daily-video-first-use-') as tmp:
            root = Path(tmp); source = root/'synthetic.mp4'; job = root/'job'
            p.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                   'color=c=darkslategray:s=360x640:r=25:d=6', '-f', 'lavfi', '-i',
                   r'aevalsrc=if(between(t\,2\,4)\,0\,0.3*sin(2*PI*440*t)):s=16000:d=6',
                   '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', '-y', source])
            raw = {'result': {'utterances': [
                {'start_time': 200, 'end_time': 1800, 'text': '首段测试',
                 'words': [{'start_time': 200, 'end_time': 1800, 'text': '首段测试'}]},
                {'start_time': 4200, 'end_time': 5800, 'text': '次段测试',
                 'words': [{'start_time': 4200, 'end_time': 5800, 'text': '次段测试'}]}]}}
            import json
            response = MagicMock()
            response.__enter__.return_value = response
            response.headers = {'X-Api-Status-Code': '20000000'}
            response.read.return_value = json.dumps(raw).encode()
            with patch.object(p, 'credentials', return_value={
                    'VOLC_API_KEY': 'synthetic-key', 'VOLC_RESOURCE_ID': 'volc.bigasr.auc_turbo'}), \
                 patch.object(p.urllib.request, 'urlopen', return_value=response) as request:
                p.prepare(source, job)
                self.assertEqual(request.call_count, 1)
                self.assertEqual(request.call_args[0][0].headers.get('X-api-key'), 'synthetic-key')
            with patch.object(p.urllib.request, 'urlopen', side_effect=AssertionError('Unexpected request')):
                p.prepare(source, job)
            cuts = p.read(job/'work/suggested-cuts.json')
            self.assertEqual(len(cuts), 1)
            self.assertTrue(2 < cuts[0][0] < cuts[0][1] < 4)

    def test_missing_glyph_rejected_before_drawing(self):
        fonts = p.overlay_fonts(1080, {})
        note = {'title':'受体', 'english':'Receptor', 'text':'5-HT₂A受体'}
        with self.assertRaisesRegex(ValueError, 'U\\+2082'):
            p.draw_overlay(1080, 1920, {}, fonts, [], [note], 'fixture')
        note['text'] = '5-HT2A受体'
        image = p.draw_overlay(1080, 1920, {}, fonts, [], [note], 'fixture')
        self.assertEqual(image.size, (1080, 1920))
        with self.assertRaisesRegex(ValueError, 'U\\+2082'):
            p.compose_cover(image, {'cover_title':'5-HT₂A'})

    def test_timeline(self):
        kept = p.keep_ranges(5, [[2,3]])
        self.assertAlmostEqual(p.mapped(3.2, kept), 2.2)
        for cuts in ([[1,2],[1.5,3]], [[-1,1]], [[0,6]]):
            with self.assertRaises(ValueError): p.keep_ranges(5, cuts)
        # sub-frame tail (2026-11-25 IMG_7955: 197.47 vs duration 197.476667 hung ffmpeg concat)
        with self.assertRaisesRegex(ValueError, 'shorter than one frame'):
            p.keep_ranges(197.476667, [[196.68, 197.47]])
        with self.assertRaisesRegex(ValueError, 'shorter than one frame'):
            p.keep_ranges(5, [[1, 2], [2.01, 3]])
        self.assertEqual(p.keep_ranges(197.476667, [[196.68, 197.476667]])[-1], (0.0, 196.68))

    def test_english_wrap(self):
        font = ImageFont.truetype(p.FONT,26)
        lines = p.wrap('剪后时间与英文 Seed-ASR',font,298)
        self.assertIn('Seed-ASR',lines)

    def test_wrap_keeps_latin_words_and_punctuation_together(self):
        # 2026-11-29: '…；Stockfish、Leela' split as 'Stockfis|h' and an English line began with ';'.
        font = ImageFont.truetype(p.CARD_FONT, 40)
        text = '逐层展开双方可能的走法并评估末端局面；Stockfish、Leela 用训练过的神经网络引导搜索。'
        for width in range(380, 700, 20):
            lines = p.wrap(text, font, width)
            self.assertEqual(''.join(lines).replace(' ', ''), text.replace(' ', ''))
            self.assertFalse(any(line.startswith(('、', '，', '。', '；')) for line in lines), lines)
            self.assertFalse(any(line.endswith('Stockfis') for line in lines), lines)
        lines = p.wrap('scores end positions; Stockfish and Leela guide it', font, 420)
        self.assertFalse(any(line.lstrip().startswith(';') for line in lines), lines)

    def test_bilingual_caption_and_card(self):
        plan = {'caption_y_fraction': .835, 'caption_scale': .85, 'annotation_x_fraction': .02,
                'annotation_width_fraction': .37, 'annotation_y_fraction': .12, 'annotation_scale': .62}
        fonts = p.overlay_fonts(3840, plan)
        cap = {'text': '引擎平均能把高张力维持得更久', 'en': 'On average, engines keep tension high for longer'}
        self.assertEqual(p.cap_text(cap), cap['text'] + '\n' + cap['en'])
        self.assertEqual(p.cap_text({'text': '中文'}), '中文')
        note = {'title': '张力', 'english': 'Strategic tension', 'text': '棋子间吃子与保护关系的数量及串联程度。',
                'en_text': 'The number of capture and defense relations between pieces, and how interlinked they are.'}
        image = p.draw_overlay(3840, 2160, plan, fonts, [p.cap_text(cap)], [note], 'fixture')
        self.assertEqual(image.size, (3840, 2160))
        # English drawn below the Chinese caption: some opaque pixels near the bottom of the block.
        self.assertIsNotNone(image.crop((0, int(2160*.92), 3840, 2160)).getbbox())
        with self.assertRaisesRegex(ValueError, 'English caption wraps'):
            p.draw_overlay(3840, 2160, plan, fonts, [cap['text'] + '\n' + 'word ' * 60], [], 'fixture')
        with self.assertRaisesRegex(ValueError, 'English body .* exceeds four lines'):
            p.draw_overlay(3840, 2160, plan, fonts, [], [{**note, 'en_text': 'long sentence ' * 40}], 'fixture')
        with self.assertRaisesRegex(ValueError, 'below the frame'):
            p.draw_overlay(3840, 2160, {**plan, 'caption_y_fraction': .95}, fonts, [p.cap_text(cap)], [], 'fixture')

    def test_pause_candidates_use_word_gaps(self):
        # One utterance with a 1.2 s pause between words; only part of it is acoustically silent.
        words=[{'start_time':0,'end_time':1000},{'start_time':-1,'end_time':-1},{'start_time':2200,'end_time':3000}]
        cands,cuts=p.pause_candidates([{'start':0,'end':3,'words':words}],[[1.0,2.2]],3)
        self.assertEqual(cands,[{'start':1.0,'end':2.2,'gap':1.2,'acoustic_silence':1.2}])
        self.assertEqual(cuts,[[1.2,2.0]])
        cands,cuts=p.pause_candidates([{'start':0,'end':3,'words':words}],[],3)
        self.assertEqual(cands[0]['acoustic_silence'],0)
        self.assertEqual(cuts,[])

    def _job(self, root, editorial, size='360x640', seconds=3):
        src=root/'input.mp4'; job=root/'job'; (job/'work').mkdir(parents=True)
        p.run(['ffmpeg','-v','error','-f','lavfi','-i',f'color=c=black:s={size}:r=30:d={seconds}',
               '-f','lavfi','-i',f'sine=frequency=440:duration={seconds}','-c:v','libx264','-c:a','aac','-shortest','-y',src])
        p.write(job/'source.json',{'path':str(src),'duration':seconds,'sha256':'test'})
        p.write(job/'editorial.json',approved_titles({'reviewed':True,'source_evidence':[{'type':'synthetic fixture'}],'cuts':[],
                'cover_title':'测试','cover_time':1,'platforms':{'wechat_channels':{'title':'合成测试短标题','description':'','tags':[]}},**editorial}))
        return job

    def test_unconfirmed_title_blocks_render_and_cover(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-title-') as tmp:
            job = self._job(Path(tmp), {'captions': [{'start': .2, 'end': 2.8, 'text': '字幕'}]})
            approved = p.read(job/'editorial.json')
            for changed in (
                {**approved, 'title_approval': None},
                {**approved, 'cover_title': '新封面'},
                {**approved, 'platforms': {'wechat_channels': {'title': '新发布标题'}}},
            ):
                p.write(job/'editorial.json', changed)
                for action in (p.render, p.cover):
                    with self.assertRaisesRegex(ValueError, 'confirm the exact'):
                        action(job)
            self.assertFalse((job/'cover.jpg').exists())
            self.assertFalse((job/'video.mp4').exists())

    def test_wechat_short_title_rules(self):
        self.assertIsNone(p.wechat_short_title_problem('细胞里的能量 ATP怎么来？'))
        self.assertIsNone(p.wechat_short_title_problem('《科学美国人》：100%℃'))
        self.assertIn('6-16', p.wechat_short_title_problem('短标题'))
        self.assertIn('6-16', p.wechat_short_title_problem('这是一个用来测试长度上限的二十个字的标题'))
        self.assertIn('，', p.wechat_short_title_problem('测试标题，含标点'))
        self.assertIn('！', p.wechat_short_title_problem('测试标题含标点！'))
        with tempfile.TemporaryDirectory(prefix='daily-video-short-title-') as tmp:
            job = self._job(Path(tmp), {'captions': [{'start': .2, 'end': 2.8, 'text': '字幕'}]})
            plan = p.read(job/'editorial.json')
            plan['platforms']['wechat_channels']['title'] = '测试标题，含标点'
            plan['title_approval']['platform_titles']['wechat_channels'] = '测试标题，含标点'
            p.write(job/'editorial.json', plan)
            with self.assertRaisesRegex(ValueError, 'short title'):
                p.render(job, require_preview=False)

    def test_layout_errors_fail_before_encode(self):
        cap=[{'start':.2,'end':2.8,'text':'字幕'}]
        cases=[{'captions':cap,'caption_y_fraction':.78},
               {'captions':cap,'annotation_y_fraction':.6,'annotations':[{'start':.2,'end':2,'title':'说明','spoken':'字幕','text':'解释框压住字幕。'*4}]},
               {'captions':cap,'annotations':[{'start':.2,'end':2,'title':'甲','spoken':'字幕','text':'一'},{'start':1.5,'end':2.5,'title':'乙','spoken':'字幕','text':'二'}]},
               {'captions':cap,'annotations':[{'start':.2,'end':2,'title':'说明','text':'没有口播锚点。'}]},
               {'captions':cap,'annotations':[{'start':.2,'end':2,'title':'字幕','spoken':'字幕','text':'字幕显示文字，但不等于理解。'}]}]
        for editorial in cases:
            with tempfile.TemporaryDirectory(prefix='daily-video-layout-') as tmp:
                job=self._job(Path(tmp),editorial)
                with self.assertRaises(ValueError): p.render(job, require_preview=False)
                self.assertFalse((job/'video.mp4').exists())

    def test_check_refuses_stale_render(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-stale-') as tmp:
            job=self._job(Path(tmp),{'captions':[{'start':.2,'end':2.8,'text':'字幕'}]})
            p.render(job, require_preview=False)
            plan=p.read(job/'editorial.json'); plan['captions'][0]['text']='改过的字幕'; p.write(job/'editorial.json',plan)
            with self.assertRaises(ValueError): p.check(job)

    def test_resolution_change_requires_exact_approval(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-resolution-') as tmp:
            job = self._job(Path(tmp), {'captions': [{'start': .2, 'end': 2.8, 'text': '字幕'}]})
            source = p.read(job/'source.json')['path']
            proxy = job/'work'/'smaller.mp4'
            p.run(['ffmpeg', '-v', 'error', '-i', source, '-vf', 'scale=270:480', '-y', proxy])
            plan = p.read(job/'editorial.json')
            plan['render_input'] = 'work/smaller.mp4'
            for approval in (None, {'source': [360, 640], 'target': [240, 426]}):
                plan['resolution_approval'] = approval
                p.write(job/'editorial.json', plan)
                with self.assertRaisesRegex(ValueError, 'Render input is 270×480, original is 360×640'):
                    p.render(job, require_preview=False)
            plan['resolution_approval'] = {'source': [360, 640], 'target': [270, 480]}
            p.write(job/'editorial.json', plan)
            p.render(job, require_preview=False)
            self.assertEqual(p.check(job)['output_resolution'], (270, 480))
            manifest = p.read(job/'publish.json')
            manifest['video'] = source
            p.write(job/'publish.json', manifest)
            self.assertEqual(p.check(job)['output_resolution'], (360, 640))

    def test_platform_bottom_safe_area(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-safe-area-') as tmp:
            root=Path(tmp); src=root/'input.mp4'; job=root/'job'; (job/'work').mkdir(parents=True)
            p.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=black:s=360x640:r=30:d=3',
                   '-f','lavfi','-i','sine=frequency=440:duration=3','-c:v','libx264','-c:a','aac','-shortest','-y',src])
            p.write(job/'source.json',{'path':str(src),'duration':3,'sha256':'test'})
            p.write(job/'editorial.json',approved_titles({'reviewed':True,'source_evidence':[{'type':'synthetic fixture'}],
                'cuts':[],'captions':[{'start':.2,'end':2.8,'text':'字幕避开平台底部'}],
                'caption_y_fraction':.69,'annotation_y_fraction':.50,'annotation_scale':.8,
                'annotations':[{'start':.2,'end':2.8,'title':'说明','english':'Note','spoken':'平台底部','text':'解释框也应避开字幕。'}],
                'cover_title':'安全区域测试','cover_time':1,'platforms':{'wechat_channels':{'title':'合成测试短标题','description':'','tags':[]}}}))
            p.render(job, require_preview=False)
            p.run(['ffmpeg','-v','error','-ss','1','-i',job/'video.mp4','-frames:v','1','-y',root/'frame.png'])
            from PIL import Image
            img=Image.open(root/'frame.png').convert('RGB')
            def white(box):
                return sum(1 for r,g,b in img.crop(box).getdata() if min(r,g,b)>210)
            self.assertGreater(white((0,400,360,480)),100)
            # The lower quarter is reserved for platform controls, nickname and description.
            self.assertEqual(white((0,480,360,640)),0)

    def test_cover_title_on_chest(self):
        from PIL import Image
        frame=Image.new('RGB',(1080,1920),(40,90,60))
        cover=p.compose_cover(frame,{'cover_title':'成年大脑\n还长新神经元？'})
        self.assertEqual(cover.size,(1080,1440))
        def yellow(box):
            return sum(1 for r,g,b in cover.crop(box).getdata() if r>230 and g>190 and b<110)
        # Hook line in yellow on the chest band; the upper half stays a clean face area.
        self.assertGreater(yellow((0,1100,1080,1370)),2000)
        self.assertEqual(yellow((0,0,1080,720)),0)
        for title in ('一\n二\n三','这一行标题明显太长了一些'):
            with self.assertRaises(ValueError): p.compose_cover(frame,{'cover_title':title})
        with self.assertRaises(ValueError): p.compose_cover(frame,{'cover_title':'标题\n两行','cover_y_fraction':.8})

    def test_landscape_cover_is_4x3_with_title_inside_center_3x4(self):
        from PIL import Image
        frame=Image.new('RGB',(3840,2160),(40,90,60))
        cover=p.compose_cover(frame,{'cover_title':'线粒体的\n能量阻抗理论？'})
        self.assertEqual(cover.size,(1440,1080))
        def text(box):
            return sum(1 for r,g,b in cover.crop(box).getdata() if (r>230 and g>190 and b<110) or (r>240 and g>240 and b>240))
        # Xiaohongshu shows landscape covers 4:3; a centre 3:4 crop must still hold every glyph.
        self.assertGreater(text((315,700,1125,1030)),2000)
        self.assertEqual(text((0,0,315,1080))+text((1125,0,1440,1080)),0)
        self.assertEqual(text((0,0,1440,540)),0)
        with self.assertRaises(ValueError): p.compose_cover(frame,{'cover_title':'这一行标题明显太长了\n两行'})

    def test_render_and_subtitle_time(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-test-') as tmp:
            root=Path(tmp); src=root/'input.mp4'; job=root/'job'; (job/'work').mkdir(parents=True)
            p.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=darkslategray:s=360x640:r=30:d=5',
                   '-f','lavfi','-i','sine=frequency=440:duration=5','-c:v','libx264','-c:a','aac','-shortest','-y',src])
            p.write(job/'source.json',{'path':str(src),'duration':5,'sha256':'test'})
            p.write(job/'editorial.json',approved_titles({'reviewed':True,'source_evidence':[{'type':'synthetic fixture'}],
                'cuts':[[2,3]],'captions':[{'start':.2,'end':1.7,'text':'中文字幕测试'},
                {'start':3.2,'end':4.8,'text':'剪后时间与英文 Seed-ASR'}],'cover_title':'每日视频流程测试',
                'cover_time':1,'platforms':{'wechat_channels':{'title':'合成测试短标题','description':'测试文案','tags':['#科普']}},
                'annotation_y_fraction':.035,'annotations':[{'start':3.2,'end':4.0,'title':'术语','english':'Term','spoken':'Seed-ASR','text':'简短解释'}]}))
            p.render(job, require_preview=False)
            qa = p.check(job)
            self.assertTrue(qa['full_decode_passed'])
            self.assertEqual(qa['visual_review'],'required')
            self.assertTrue(Path(qa['contact_sheet']).is_file())
            self.assertEqual(list(job.glob('*发布文案.txt')),[])
            self.assertIn(1.85,qa['review_times'])
            self.assertIn(2.15,qa['review_times'])
            self.assertAlmostEqual(float(p.probe(job/'video.mp4')['format']['duration']),4,places=1)
            self.assertIn('00:00:02,200 --> 00:00:03,800',(job/'subtitles.srt').read_text())
            p.run(['ffmpeg','-v','error','-i',job/'video.mp4','-f','null','-'])
            p.run(['ffmpeg','-v','error','-ss','2.7','-i',job/'video.mp4','-frames:v','1','-y',root/'caption.png'])
            from PIL import Image
            img=Image.open(root/'caption.png').convert('RGB')
            # White burned-in glyphs in the expected subtitle area, not merely a generated sidecar.
            white=sum(1 for r,g,b in img.crop((0,430,360,480)).getdata() if min(r,g,b)>210)
            self.assertGreater(white,100)
            accent=sum(1 for r,g,b in img.crop((0,0,360,130)).getdata() if b>180 and g>150 and r<180)
            self.assertGreater(accent,20)
            p.run(['ffmpeg','-v','error','-ss','3.3','-i',job/'video.mp4','-frames:v','1','-y',root/'after.png'])
            after=Image.open(root/'after.png').convert('RGB')
            accent_after=sum(1 for r,g,b in after.crop((0,0,360,130)).getdata() if b>180 and g>150 and r<180)
            self.assertEqual(accent_after,0)

    def test_rerender_invalidates_previous_handoff_even_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp)/'job'; (job/'work').mkdir(parents=True)
            p.write(job/'editorial.json', {'captions': []})
            p.write(job/'work/preview-check.json', {'editorial_sha256': p.sha256_file(job/'editorial.json')})
            p.write(job/'publish-status.json', {'xiaohongshu': {'status': 'published'}})
            p.write(job/'qa-check.json', {'full_decode_passed': True})
            ctx = {'src': {}, 'plan': {}, 'kept': [], 'captions': [], 'footage': 0, 'w': 2, 'h': 2,
                   'source_size': (2, 2), 'duration': 1}
            from unittest.mock import patch
            with patch.object(p, 'require_title_approval'), patch.object(p, 'build', return_value=ctx), \
                 patch.object(p, 'chunk_specs', side_effect=RuntimeError('encode failed')):
                with self.assertRaises(RuntimeError):
                    p.render(job)
            self.assertEqual(p.read(job/'publish-status.json')['xiaohongshu']['status'], 'fields_pending')
            self.assertFalse((job/'qa-check.json').exists())

    def test_render_requires_preview_of_current_editorial(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-preview-') as tmp:
            job=self._job(Path(tmp),{'captions':[{'start':.2,'end':2.8,'text':'字幕'}],
                'annotations':[{'start':.2,'end':2.5,'title':'术语','english':'Term','spoken':'字幕','text':'简短解释框正文。'}]})
            with self.assertRaisesRegex(ValueError,'preview'): p.render(job)
            result=p.preview(job)
            self.assertTrue(Path(result['sheet']).is_file())
            self.assertFalse((job/'video.mp4').exists())
            plan=p.read(job/'editorial.json'); plan['captions'][0]['text']='字幕改过'; p.write(job/'editorial.json',plan)
            with self.assertRaisesRegex(ValueError,'preview'): p.render(job)
            p.preview(job); p.render(job)
            self.assertTrue((job/'video.mp4').exists())

    def test_numbers_keep_sign_bracket_and_unit(self):
        from PIL import ImageFont
        font = ImageFont.truetype(p.CARD_FONT, 40)
        for text, whole in (('效应量从一降到了负0.39。', '负0.39'), ('效应量从一降到-0.39。', '-0.39'), ('声音后约5–7秒增强。', '5–7'),
                            ('in rats found (2009).', '(2009)'), ('慢波占到了20%及以上', '20%')):
            for width in range(160, 440, 10):
                lines = p.wrap(text, font, width)
                self.assertTrue(any(whole in line for line in lines), (text, width, lines))

    def test_fix_reencodes_only_touched_chunks(self):
        from unittest import mock
        from PIL import Image
        with tempfile.TemporaryDirectory(prefix='daily-video-chunks-') as tmp, mock.patch.object(p, 'CHUNK_SECONDS', 1):
            job = self._job(Path(tmp), {'captions': [{'start': .2, 'end': .8, 'text': '一'}, {'start': 2.2, 'end': 2.8, 'text': '二'}]})
            frames = job/'work'/'graphic'; frames.mkdir()
            for i in range(27):
                Image.new('RGBA', (360, 640), (255, 0, 0, 255)).save(frames/f'{i:04}.png')
            plan = p.read(job/'editorial.json')
            plan['graphic'] = {'start': .9, 'end': 1.8, 'frames': 'work/graphic'}
            p.write(job/'editorial.json', plan)
            calls, real = [], p.encode_chunk
            with mock.patch.object(p, 'encode_chunk', lambda ctx, c, *rest: (calls.append(c['key']), real(ctx, c, *rest))[1]):
                p.render(job, require_preview=False)
                self.assertEqual(len(calls), 3)
                calls.clear(); p.render(job, require_preview=False)
                self.assertEqual(calls, [])
                plan['captions'][1]['text'] = '改'
                p.write(job/'editorial.json', plan)
                p.render(job, require_preview=False)
                self.assertEqual(len(calls), 1)
            self.assertTrue(p.check(job)['full_decode_passed'])
            # The full-screen graphic crosses a chunk boundary: present on both sides, absent outside it.
            for t, red in ((.5, False), (.95, True), (1.05, True), (1.7, True), (1.9, False)):
                p.run(['ffmpeg', '-v', 'error', '-ss', t, '-i', job/'video.mp4', '-frames:v', '1', '-y', job/'f.png'])
                r, g, b = Image.open(job/'f.png').convert('RGB').getpixel((180, 100))
                self.assertEqual(r > 180 and g < 70, red, (t, r, g, b))
            self.assertEqual(len(list((job/'work'/'chunks').glob('*.mp4'))), 3)

    def test_orphan_and_wrapped_english_rejected(self):
        self.assertTrue(p.orphan_tail(['第一行很长很长','触。']))
        self.assertFalse(p.orphan_tail(['第一行','连接组含 VNC。']))
        self.assertFalse(p.orphan_tail(['只有一行']))
        cap=[{'start':.2,'end':2.8,'text':'字幕'}]
        for note in ({'title':'说明','english':'A very long English name that cannot fit on one line at all','spoken':'字幕','text':'正文。'},):
            with tempfile.TemporaryDirectory(prefix='daily-video-wrap-') as tmp:
                job=self._job(Path(tmp),{'captions':cap,'annotation_width_fraction':.5,'annotations':[{'start':.2,'end':2,**note}]})
                with self.assertRaisesRegex(ValueError,'English line'): p.preview(job)

    def test_draft_captions_one_line_at_word_times(self):
        with tempfile.TemporaryDirectory(prefix='daily-video-draft-') as tmp:
            job=self._job(Path(tmp),{'captions':[],'cuts':[[1.0,1.1]]},size='640x360')
            text='呃，今天我们讨论神经元的连接组和多巴胺神经元的学习规则，然后看看过瘾的大脑。'
            words=[]; t=0.1
            for ch in text:
                if ch in '，。': continue
                words.append({'text':ch,'start_time':round(t*1000),'end_time':round((t+.05)*1000)}); t+=.06
            p.write(job/'work'/'transcript.json',[{'start':.1,'end':t,'text':text,'words':words}])
            p.write(job/'work'/'caption-fixes.json',{'replace':[['过瘾','果蝇']]})
            out=p.draft_captions(job)
            font=p.overlay_fonts(640,{})['caption']
            self.assertTrue(all(len(p.wrap(c['text'],font,640*.83))==1 for c in out))
            joined=''.join(c['text'] for c in out)
            self.assertNotIn('呃',joined); self.assertIn('果蝇',joined)
            starts={w['start_time']/1000 for w in words}
            self.assertTrue(all(c['start'] in starts for c in out))
            self.assertTrue(all(not (c['start']<1.1 and c['end']>1.0) for c in out))
            self.assertFalse(any(c['text'].startswith('元') or c['text'].endswith('神经') for c in out))

if __name__=='__main__': unittest.main()
