"""Run the experimental page and card-outline detectors on a local image."""
import argparse
import json
from pathlib import Path

from PIL import Image

from chapter_screen import page_kind
from vision import card_boxes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--hand-region', type=int, nargs=4, metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'))
    options = parser.parse_args()
    with Image.open(options.image) as source:
        image = source.convert('RGB')
    result = {'page': page_kind(image)}
    if options.hand_region:
        result['cards'] = [list(map(int, box)) for box in card_boxes(image, tuple(options.hand_region))]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
