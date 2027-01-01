"""Build tiny UI-counter references from the recorded game screenshots."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2
from liming_maze_assistant import cv_imread_unicode, normalize_frame

output=Path('assets/role_selection_counters')
output.mkdir(exist_ok=True)
templates={}
for selected in range(4):
    f=normalize_frame(cv_imread_unicode(f'tests/fixtures/initial_role_selection_{selected}_of_3.png'))
    templates[selected,3]=cv2.cvtColor(f[62:76,780:807],cv2.COLOR_BGR2GRAY)
f=normalize_frame(cv_imread_unicode('tests/fixtures/role_selection_bottom_0_of_1.png'))
templates[0,1]=cv2.cvtColor(f[62:76,780:807],cv2.COLOR_BGR2GRAY)
# The missing combinations reuse captured digits at the same font baseline;
# no generated text/font or invented screenshot is used as test evidence.
t=templates[0,1].copy()
t[:,:14]=255
t[:,2:14]=templates[1,3][:,:12]
templates[1,1]=t
for selected in range(3):
    t=templates[selected,3].copy()
    t[:,17:]=255
    t[:,17:25]=templates[2,3][:,3:11]
    templates[selected,2]=t
for (selected,total),crop in templates.items():
    cv2.imwrite(str(output/f'{selected}_{total}.png'),crop)
print('Saved',len(templates),'counter templates')
