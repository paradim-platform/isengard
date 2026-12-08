from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.views.decorators.http import require_POST

from apps.albums.services.access import get_album_for
from apps.albums.services.favorites import set_favorite


@require_POST
async def favorite_album(request: HttpRequest, album_id: str) -> HttpResponse:
    """Star (``favorite=1``) or unstar (``favorite=0``) an album the user sees. HTMX swaps the star; without JS, back to the album."""
    user = await request.auser()
    album = await get_album_for(user, album_id)
    favorite = request.POST.get('favorite') == '1'
    await set_favorite(user, album, favorite)

    if request.headers.get('HX-Request'):
        context = {'album': album, 'is_favorite': favorite, 'compact': request.POST.get('compact') == '1'}
        return TemplateResponse(request, 'partials/favorite_button.html', context)
    return redirect('album_studies', album_id=album.album_id)
