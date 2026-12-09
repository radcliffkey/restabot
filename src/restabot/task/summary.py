import argparse
import asyncio
import datetime
import logging
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from google import genai
from google.genai.types import GenerateContentConfig, GenerateContentResponse, ThinkingConfig, ThinkingLevel

from restabot.model import DailySummary, OcrTaskOutput, Restaurant, SummaryTaskInput, SummaryTaskOutput
from restabot.util import retry_with_exponential_backoff

LOG = logging.getLogger(f'{__package__}.summary')

MODEL = 'gemini-4-hydrogen'

SUMMARY_PROMPT_TMPL = (
    'Please analyze the following restaurant menus and create a listing.'
    '- Select only menus for {date} ({day_of_week}). If the menu applies to the whole current week, include it.'
    ' If the menu has no date info, include it.\n'
    '- Create a listing written in Czech language\n'
    '- Do not omit any dishes (ignore drinks), but correct spelling and duplicates\n'
    '- Arrange the information in common format:'
    ' {{dish name with capitalized first letter, but not all caps}} ({{side dishes and description}}) – {{price}} Kč. '
    'Omit the price if it is unknown.\n'
    '- Prefix vegetarian dishes with 🌿 emoji.\n'
    '- Prefix non-vegetarian dishes with a suitable emoji for given dish. Be creative!\n'
    '- Use Markdown format: common H1 heading, H2 headings for restaurants, bullet points for dishes, etc.\n'
    'The input is in YAML format and was automatically extracted by OCR; it can contain errors.\n\n'
    'Restaurant menus:\n\n'
    '{menus}'
)


def summary_from_response(response: GenerateContentResponse) -> DailySummary:
    """
    Build a summary from a plain-text model response.

    :param response: Gemini generateContent response.
    :return: Summary whose text is the model's visible reply.
    :raises ValueError: If the response has no visible text.
    """
    text = (response.text or '').strip()
    if not text:
        finish_reason = response.candidates[0].finish_reason if response.candidates else None
        raise ValueError(f'Empty summary (finish_reason={finish_reason})')
    return DailySummary(text=text)


def get_summary_prompt(date: datetime.date, menus: list[dict[str, object]]) -> str:
    day_of_week = date.strftime('%A')  # Get full day name in English

    menus_text = '\n\n'.join(yaml.dump(menu, indent=2, allow_unicode=True, sort_keys=False) for menu in menus)
    return SUMMARY_PROMPT_TMPL.format(date=date.isoformat(), day_of_week=day_of_week, menus=menus_text)


async def summary_task(input: SummaryTaskInput) -> SummaryTaskOutput:
    """
    Summarize the menus for given day from the OCR output.
    :param input: task input (config, OCR output (contains date field))
    :return: output structure with summary and date.
    """
    with input.site_config_file.open('rt', encoding='utf-8') as f:
        site_data = yaml.safe_load(f)
    restaurants = {r['id']: Restaurant.model_validate(r) for r in site_data['restaurants']}

    ocr_output = OcrTaskOutput.model_validate_json(input.ocr_output_file.read_text(encoding='utf-8'))

    menus: list[dict[str, object]] = []
    for result in ocr_output.results:
        restaurant = restaurants[result.id]
        menus.append(
            {
                'name': restaurant.name,
                'menus': result.data.model_dump()['daily_menus'],
            }
        )

    if not menus:
        return SummaryTaskOutput(summary=DailySummary(text='No menus available for analysis.'), date=ocr_output.date)

    client = genai.Client(api_key=os.getenv('GEMINI_API_KEY'))
    prompt = get_summary_prompt(ocr_output.date, menus)

    try:
        async with client.aio:

            async def generate_content():
                response = await client.aio.models.generate_content(
                    model=MODEL,
                    contents=prompt,
                    config=GenerateContentConfig(
                        temperature=0.0,
                        max_output_tokens=65536,
                        thinking_config=ThinkingConfig(thinking_level=ThinkingLevel.LOW),
                    ),
                )
                return summary_from_response(response)

            parsed_summary = await retry_with_exponential_backoff(generate_content)
            return SummaryTaskOutput(summary=parsed_summary, date=ocr_output.date)
    except Exception as e:
        LOG.error(f'Failed to generate summary: {e}', exc_info=True)
        return SummaryTaskOutput(summary=DailySummary(text=f'Error generating summary: {str(e)}'), date=ocr_output.date)
    finally:
        client.close()


async def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

    parser = argparse.ArgumentParser(description='Generate summary of restaurant menus')
    parser.add_argument('--sites', required=True, help='Path to YAML file containing restaurant website data')
    parser.add_argument('--ocr-output', required=True, help='Path to OCR output file')
    parser.add_argument('--out-file', required=True, help='Path to output file')
    args = parser.parse_args()

    load_dotenv()
    if not os.getenv('GEMINI_API_KEY'):
        raise ValueError('GEMINI_API_KEY is not set')

    result = await summary_task(
        SummaryTaskInput(site_config_file=Path(args.sites), ocr_output_file=Path(args.ocr_output))
    )

    out_file = Path(args.out_file).resolve()
    LOG.info(f'Writing output to {out_file}')
    Path(out_file).write_text(result.summary.text, encoding='utf-8')


if __name__ == '__main__':
    asyncio.run(main())
