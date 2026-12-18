"""Diary, wiki, progress photos, recommendations, and location tools."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field

from ..common import Detail, ToolArgs, ds, err, set_fields
from ..registry import register


class DiaryArgs(ToolArgs):
    date: Optional[str] = Field(
        default=None,
        description="Single date (YYYY-MM-DD) for a full day summary (diary + biometrics + nutrition + workouts + wiki).",
    )
    start_date: Optional[str] = Field(default=None, description="Range start date (YYYY-MM-DD).")
    end_date: Optional[str] = Field(default=None, description="Range end date (YYYY-MM-DD).")
    days: Optional[int] = Field(default=None, description="Lookback window in days (default 7 when no single date is given).")
    detail: Detail = Field(default="standard", description="Use detail='full' to include raw Oura payloads.")
    include_images: Optional[bool] = Field(
        default=None,
        description=(
            "Include inline embedded images. Defaults to True for single-date calls and False for date-range / days "
            "calls so multi-day responses stay fast and under MCP SSE size limits."
        ),
    )


@register(
    name="get_diary",
    description=(
        "Read daily diary summary for a single date (includes resized embedded images by default) or diary entries "
        "across a date range (text-only by default; pass include_images=True or read a single date for images)."
    ),
    args_model=DiaryArgs,
    read_only=True,
    category="journal",
)
def get_diary(args: DiaryArgs):
    d = ds()
    full = args.detail == "full"
    if args.date and not args.start_date and not args.end_date and args.days is None:
        inc = True if args.include_images is None else args.include_images
        return d.get_diary_summary(target_date=args.date, include_raw=full, include_images=inc)
    if args.date is None and args.start_date is None and args.end_date is None and args.days is None:
        inc = True if args.include_images is None else args.include_images
        return d.get_diary_summary(target_date=None, include_raw=full, include_images=inc)
    inc = False if args.include_images is None else args.include_images
    if args.date and args.days is not None and not args.start_date and not args.end_date:
        return d.get_diary_entries(
            start_date=None,
            end_date=args.date,
            days=args.days,
            include_raw=full,
            include_images=inc,
        )
    return d.get_diary_entries(
        start_date=args.start_date or args.date,
        end_date=args.end_date,
        days=7 if args.days is None else args.days,
        include_raw=full,
        include_images=inc,
    )


class WikiReadArgs(ToolArgs):
    action: Literal["get", "list", "search", "backlinks"] = Field(
        default="get",
        description="'get' (read a page by title), 'list' (list pages), 'search' (full-text search), or 'backlinks' (pages linking to title).",
    )
    title: Optional[str] = Field(default=None, description="Page title (required for action='get' or 'backlinks'; e.g. '2026-11-19').")
    query: Optional[str] = Field(default=None, description="Search query (for action='search' or optional filter for 'list').")
    limit: int = Field(default=30, description="Max results for list/search.")
    include_images: bool = Field(
        default=True,
        description="Include resized inline embedded images when action='get' (default True).",
    )


@register(
    name="get_wiki",
    description="Read, list, search, or inspect backlinks in the personal wiki / daily notes graph.",
    args_model=WikiReadArgs,
    read_only=True,
    category="journal",
)
def get_wiki(args: WikiReadArgs):
    d = ds()
    if args.action == "list":
        return d.list_wiki_pages(query=args.query, limit=args.limit)
    if args.action == "search":
        if not args.query:
            return err("query is required for action='search'.")
        return d.search_wiki(query=args.query, limit=args.limit)
    if args.action == "backlinks":
        if not args.title:
            return err("title is required for action='backlinks'.")
        return d.get_wiki_backlinks(title=args.title)
    if not args.title:
        return err("title is required for action='get'.")
    return d.get_wiki_page(title=args.title, include_images=args.include_images)


class WikiWriteArgs(ToolArgs):
    action: Literal["add_blocks", "update_block", "append_ai_note", "set_ai_notes"] = Field(
        description=(
            "'add_blocks' (append outline blocks to a page), 'update_block' (edit a single block by block_id), "
            "'append_ai_note' (append to the separate AI notes margin), or 'set_ai_notes' (replace AI notes margin)."
        ),
    )
    title: Optional[str] = Field(default=None, description="Page title (required for add_blocks, append_ai_note, set_ai_notes).")
    blocks: Optional[list[Any]] = Field(
        default=None,
        description="List of block objects ({content, children?}) for action='add_blocks'.",
    )
    parent_block_id: Optional[int] = Field(default=None, description="Optional parent block ID for action='add_blocks'.")
    position: Optional[Literal["start", "end"]] = Field(default="end", description="Insert position for action='add_blocks'.")
    time: Optional[str] = Field(default=None, description="Optional HH:MM timestamp for daily-note blocks.")
    block_id: Optional[int] = Field(default=None, description="Block ID for action='update_block'.")
    content: Optional[str] = Field(default=None, description="Text content for update_block, append_ai_note, or set_ai_notes.")


@register(
    name="update_wiki",
    description=(
        "Write to the personal wiki or its AI-notes margin. "
        "For add_blocks and update_block: Only call this when the user has asked to record or edit his own "
        "diary/wiki text, written in first person. Never use it for your own memory or commentary — "
        "use action='append_ai_note' (or 'set_ai_notes') for AI notes instead."
    ),
    args_model=WikiWriteArgs,
    read_only=False,
    destructive=False,
    idempotent=False,
    not_counted_reason="write",
    scrub_group="wiki",
)
def update_wiki(args: WikiWriteArgs) -> str:
    d = ds()
    a = args.action
    if a == "add_blocks":
        if args.title is None or args.blocks is None:
            return err("action='add_blocks' requires title and blocks.")
        return d.add_wiki_blocks(
            title=args.title,
            blocks=args.blocks,
            parent_block_id=args.parent_block_id,
            position=args.position or "end",
            time=args.time,
        )
    if a == "update_block":
        if args.block_id is None or args.content is None:
            return err("action='update_block' requires block_id and content.")
        return d.update_wiki_block(block_id=args.block_id, content=args.content)
    if a == "append_ai_note":
        if args.title is None or args.content is None:
            return err("action='append_ai_note' requires title and content.")
        return d.append_wiki_ai_note(title=args.title, note=args.content)
    if args.title is None or args.content is None:
        return err("action='set_ai_notes' requires title and content.")
    return d.set_wiki_ai_notes(title=args.title, content=args.content)


class ProgressPhotosArgs(ToolArgs):
    ids: Optional[list[int]] = Field(
        default=None,
        description="Specific photo IDs to fetch as inline images (omit to list photo metadata by date).",
    )
    start_date: Optional[str] = Field(default=None, description="Start date (YYYY-MM-DD) when listing.")
    end_date: Optional[str] = Field(default=None, description="End date (YYYY-MM-DD) when listing.")
    limit: int = Field(default=50, description="Max photos to list.")


@register(
    name="get_progress_photos",
    description="List body progress photo metadata by date range, or fetch specific photos as inline images by ids.",
    args_model=ProgressPhotosArgs,
    read_only=True,
    not_counted_reason="meta (HUD-404: photos are not an activation source)",
)
def get_progress_photos(args: ProgressPhotosArgs):
    d = ds()
    if args.ids is not None:
        return d.get_progress_photos(ids=args.ids)
    return d.list_progress_photos(start_date=args.start_date, end_date=args.end_date, limit=args.limit)


MediaType = Literal["book", "movie", "tv"]
RecStatus = Literal["queued", "in_progress", "done", "dropped"]
RecRating = Literal["loved", "liked", "meh", "disliked"]


class GetRecommendationsArgs(ToolArgs):
    media_type: Optional[MediaType] = Field(default=None, description="Filter by 'book', 'movie', or 'tv'.")
    status: Optional[RecStatus] = Field(default=None, description="Filter by status (queued, in_progress, done, dropped).")
    limit: Optional[int] = Field(default=None, description="Maximum items to return.")


@register(
    name="get_recommendations",
    description="List the user's saved book, movie, and TV recommendations.",
    args_model=GetRecommendationsArgs,
    read_only=True,
    not_counted_reason="the list Claude fills, not health data (HUD-392)",
    scrub_group="recommendations",
)
def get_recommendations(args: GetRecommendationsArgs) -> str:
    return ds().list_recommendations(media_type=args.media_type, status=args.status, limit=args.limit)


_REC_UPDATE_FIELDS = (
    "status", "rating", "notes", "title", "media_type",
    "creator", "year", "why", "where_to_watch", "recommended_by",
)


class ManageRecommendationArgs(ToolArgs):
    action: Literal["add", "update", "delete"] = Field(description="Mutation action.")
    id: Optional[int] = Field(default=None, description="Recommendation ID (required for update/delete).")
    media_type: Optional[MediaType] = Field(default=None, description="Media type (required for action='add').")
    title: Optional[str] = Field(default=None, description="Title (required for action='add').")
    creator: Optional[str] = None
    year: Optional[int] = None
    why: Optional[str] = None
    where_to_watch: Optional[str] = None
    recommended_by: Optional[str] = None
    status: Optional[RecStatus] = None
    rating: Optional[RecRating] = Field(
        default=None,
        description="Rating (loved, liked, meh, disliked; only allowed when status is done or dropped).",
    )
    notes: Optional[str] = None


@register(
    name="manage_recommendation",
    description=(
        "Add, update, or delete an entry on the user's books/movies/TV recommendations list. "
        "Call action='add' whenever someone recommends a book, movie, or TV show they want to read or watch."
    ),
    args_model=ManageRecommendationArgs,
    read_only=False,
    destructive=True,
    idempotent=False,
    not_counted_reason="write",
    scrub_group="recommendations",
    clearable_fields=(
        "rating", "notes", "creator", "year", "why", "where_to_watch", "recommended_by",
    ),
)
def manage_recommendation(args: ManageRecommendationArgs) -> str:
    d = ds()
    if args.action == "add":
        if not args.media_type or not args.title:
            return err("action='add' requires media_type and title.")
        return d.add_recommendation(
            media_type=args.media_type,
            title=args.title,
            creator=args.creator,
            year=args.year,
            why=args.why,
            where_to_watch=args.where_to_watch,
            recommended_by=args.recommended_by,
        )
    if args.id is None:
        return err(f"action='{args.action}' requires id.")
    if args.action == "update":
        return d.update_recommendation(id=args.id, **set_fields(args, _REC_UPDATE_FIELDS))
    return d.delete_recommendation(id=args.id)


class LocationArgs(ToolArgs):
    granularity: Literal["day", "visits", "fixes"] = Field(
        default="day",
        description="'day' (single-day timeline & places), 'visits' (clustered place stays), or 'fixes' (raw GPS points).",
    )
    date: Optional[str] = Field(default=None, description="Date (YYYY-MM-DD) for granularity='day'.")
    start_date: Optional[str] = Field(default=None, description="Start date or ISO timestamp for visits/fixes.")
    end_date: Optional[str] = Field(default=None, description="End date or ISO timestamp for visits/fixes.")
    limit: Optional[int] = Field(default=None, description="Max rows for visits (default 200) or fixes (default 500).")


@register(
    name="get_location",
    description="Read personal location timeline: a single day's places, clustered visits, or raw GPS fixes.",
    args_model=LocationArgs,
    read_only=True,
    category="location",
    gate="mike_only",
)
def get_location(args: LocationArgs) -> str:
    d = ds()
    if args.granularity == "visits":
        return d.get_visits(start=args.start_date, end=args.end_date, limit=200 if args.limit is None else args.limit)
    if args.granularity == "fixes":
        return d.get_location_fixes(start=args.start_date, end=args.end_date, limit=500 if args.limit is None else args.limit)
    return d.get_location_day(target_date=args.date)
