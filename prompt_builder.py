from typing import Optional

from project_store import Project, Segment

NEGATIVE_LIST = [
    "text",
    "letters",
    "numbers",
    "captions",
    "subtitles",
    "watermarks",
    "warped logos",
    "glitchy typography",
    "signage",
    "UI overlays"
]


def _global_context(project: Project) -> str:
    parts = [
        "16:9 cinematic commercial, premium lighting, smooth camera motion.",
        "Realistic high-end product/brand visuals.",
        "Avoid text inside generated video; overlays are added in post.",
        f"Brand: {project.company_name}.",
        f"Website: {project.website}.",
        f"Visual style: {project.visual_style}." if project.visual_style else "",
        f"Offer headline: {project.offer_headline}." if project.offer_headline else "",
        f"Offer benefits: {project.offer_benefits}." if project.offer_benefits else "",
        f"CTA: {project.offer_cta}." if project.offer_cta else "",
        f"Negative: {', '.join(NEGATIVE_LIST)}."
    ]
    return " ".join([p for p in parts if p])


def build_segment_prompt(project: Project, segment: Segment, prompt_delta: Optional[str] = None) -> str:
    beat_instructions = {
        "hook": "Hook: attention-grabbing opener that sets the visual tone.",
        "solution": "Solution: show the product/service solving the key problem.",
        "proof": "Proof: show quality cues, outcomes, or credibility visually.",
        "cta": "CTA: strong call-to-action conveyed through visuals only."
    }

    prompt = f"{_global_context(project)} Beat ({segment.beat}): {beat_instructions[segment.beat]}"
    if prompt_delta:
        prompt += f" Refine: {prompt_delta}."

    if len(prompt) > 1200:
        prompt = prompt[:1190].rstrip() + "..."
    return prompt
