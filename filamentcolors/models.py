import colorsys
import os
import random
import time
from datetime import UTC
from io import BytesIO
from pathlib import Path
from typing import List, Tuple, Union
from urllib.parse import quote as urlquote
from urllib.parse import urlencode, urlsplit, urlunparse

from colormath.color_conversions import convert_color
from colormath.color_diff import delta_e_cie2000
from colormath.color_objects import LabColor, sRGBColor
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.images import ImageFile
from django.core.files.storage import default_storage
from django.db import models, transaction
from django.db.models.query import QuerySet
from django.template.defaultfilters import slugify
from django.urls import reverse
from django.utils import timezone
from html2image import Html2Image
from PIL import Image as Img
from taggit.managers import TaggableManager

from filamentcolors.colors import Color, clamp
from filamentcolors.constants import ILLUMINANT, OBSERVER_ANGLE
from filamentcolors.exceptions import ForeignKeyLoop, UnknownSlugOrID


class DistanceMixin:
    def get_distance_to(self, lab: tuple | LabColor) -> float:
        # Accept a LabColor or (L, a, b) tuple and compute Delta E to this object
        if isinstance(lab, LabColor):
            target_color = lab
        else:
            # tuple: ensure it's (L, a, b)
            target_color = LabColor(lab[0], lab[1], lab[2], OBSERVER_ANGLE, ILLUMINANT)
        # Ensure consistent illuminant/observer
        try:
            target_color.set_illuminant(ILLUMINANT)
            target_color.set_observer(OBSERVER_ANGLE)
        except Exception:
            pass
        # Determine self color in LAB without relying on hex, if possible
        try:
            if (
                getattr(self, "lab_l", None) is not None
                and getattr(self, "lab_a", None) is not None
                and getattr(self, "lab_b", None) is not None
            ):
                self_color = LabColor(
                    self.lab_l, self.lab_a, self.lab_b, OBSERVER_ANGLE, ILLUMINANT
                )
            elif (
                getattr(self, "rgb_r", None) is not None
                and getattr(self, "rgb_g", None) is not None
                and getattr(self, "rgb_b", None) is not None
            ):
                self_color = convert_color(
                    sRGBColor(self.rgb_r, self.rgb_g, self.rgb_b, is_upscaled=True),
                    LabColor,
                )
            else:
                # As a last resort, fall back to hex
                self_color = convert_color(
                    sRGBColor.new_from_rgb_hex(self.hex_color), LabColor
                )
        except Exception:
            self_color = convert_color(
                sRGBColor.new_from_rgb_hex(self.hex_color), LabColor
            )
        return delta_e_cie2000(target_color, self_color)


class CSSMixin:
    # this is on the swatch class
    hex_color: str
    # these values are just what I think looks good
    BTN_BG_HOVER_PERCENT = -17
    BTN_BG_BORDER_HOVER_PERCENT = -23
    BTN_ACTIVE_BORDER_PERCENT = BTN_BG_HOVER_PERCENT - 10

    def get_text_color(self, hex_code: str = None) -> str:
        # returns the CSS hex color for the text color based on the background color
        if not hex_code:
            hex_code = self.hex_color
        hex_code = hex_code.lstrip("#")

        # Convert the hex color to RGB
        r, g, b = tuple(int(hex_code[i : i + 2], 16) for i in (0, 2, 4))

        # Calculate the relative luminance
        luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255

        # Choose the text color based on the luminance
        return "#000000" if luminance > 0.5 else "#ffffff"

    def get_bg_hover_color(self, hex_code: str = None) -> str:
        if not hex_code:
            hex_code = self.hex_color
        return self.adjust_hex_shade(hex_code, self.BTN_BG_HOVER_PERCENT)

    def get_hover_text_color(self, hex_code: str = None) -> str:
        if not hex_code:
            hex_code = self.hex_color
        return self.get_text_color(self.get_bg_hover_color(hex_code))

    def get_focus_shadow_rgb(self, hex_code: str = None) -> str:
        if not hex_code:
            hex_code = self.hex_color
        return ",".join(
            [str(i) for i in self.adjust_hex_shade(hex_code, 15, return_rgb=True)]
        )

    def get_hover_border_color(self, hex_code: str = None) -> str:
        if not hex_code:
            hex_code = self.hex_color
        return self.adjust_hex_shade(hex_code, self.BTN_BG_BORDER_HOVER_PERCENT)

    def get_active_border_color(self, hex_code: str = None) -> str:
        if not hex_code:
            hex_code = self.hex_color
        return self.adjust_hex_shade(hex_code, self.BTN_ACTIVE_BORDER_PERCENT)

    def adjust_hex_shade(
        self, hex_code, percent, return_rgb: bool = False
    ) -> tuple | str:
        """
        Adjusts a hex color by a given percentage lighter or darker.
        The percent is how much to adjust the shade (e.g., -10 for 10% darker,
         +5 for 5% lighter).
        """
        hex_code = hex_code.lstrip("#")
        r, g, b = tuple(int(hex_code[i : i + 2], 16) for i in (0, 2, 4))
        h, l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)

        # Adjust lightness by the given percentage
        l = max(0, min(1, l * (1 + percent / 100)))

        # Convert back to RGB
        r, g, b = colorsys.hls_to_rgb(h, l, s)
        r, g, b = round(r * 255), round(g * 255), round(b * 255)

        if return_rgb:
            return r, g, b

        return f"#{r:02x}{g:02x}{b:02x}"


class Manufacturer(models.Model):
    name = models.CharField(max_length=160)
    website = models.URLField(null=True, blank=True, max_length=2000)
    swap_purchase_buttons = models.BooleanField(
        default=False,
        help_text="List the manufacturer purchase link above the Amazon button.",
    )
    affiliate_portal = models.CharField(max_length=2000, null=True, blank=True)
    affiliate_url_param = models.CharField(max_length=150, null=True, blank=True)
    awin_affiliate_id = models.CharField(
        max_length=150,
        null=True,
        blank=True,
        help_text=(
            "Awin affiliate ID for tracking. If this is provided, urls will be rebuilt"
            " in the Awin format."
        ),
    )
    parent_company_name = models.CharField(
        max_length=160, null=True, blank=True, help_text="Used for purchase buttons."
    )
    slug = models.SlugField(max_length=160, null=True, blank=True)

    def is_mfr_affiliate_link(self):
        return any(
            [self.affiliate_portal, self.affiliate_url_param, self.awin_affiliate_id]
        )

    @property
    def get_possessive_apostrophe(self):
        return "'" if self.name.endswith("s") else "'s"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(
                self.parent_company_name if self.parent_company_name else self.name
            )
        super(Manufacturer, self).save(*args, **kwargs)

    def get_slug_from_id_or_slug(self, slug_or_id: str | int) -> str:
        mfr_id = False
        if isinstance(slug_or_id, int) or slug_or_id.isdigit():
            mfr_id = True

        if mfr_id:
            return Manufacturer.objects.get(id=slug_or_id).slug

        # we must have a slug left. May not be valid... but we'll try it later.
        return slug_or_id

    def get_display_name(self):
        return self.parent_company_name if self.parent_company_name else self.name

    def __str__(self):
        return self.name


class DeadLink(models.Model):
    LINK_TYPE_CHOICES = [
        ("mfr", "Manufacturer"),
        ("amazon", "Amazon"),
        ("retailer", "Retailer"),
    ]
    # need to finish flow for retailer support
    current_url = models.URLField(max_length=2000)
    suggested_url = models.URLField(max_length=2000, null=True, blank=True)
    link_type = models.CharField(max_length=10, choices=LINK_TYPE_CHOICES)
    swatch = models.ForeignKey("Swatch", on_delete=models.CASCADE)
    date_added = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return (
            f"{self.swatch.manufacturer.name} {self.swatch.color_name}"
            f" {self.swatch.filament_type.name} - {self.current_url}"
        )

    def resolve(self):
        self.resolved = True
        self.date_resolved = timezone.now()
        self.save()


class Retailer(models.Model):
    """A retailer is where filament can be purchased as an alternate to direct from
    manufacturer or Amazon."""

    name = models.CharField(max_length=160)
    website = models.URLField(null=True, blank=True, max_length=2000)
    affiliate_url_param = models.CharField(max_length=150, null=True, blank=True)

    def __str__(self):
        return self.name


class PurchaseLocation(models.Model):
    retailer = models.ForeignKey(Retailer, on_delete=models.CASCADE)
    url = models.URLField(null=True, blank=True, max_length=2000)
    swatch = models.ForeignKey("Swatch", on_delete=models.CASCADE)

    def __str__(self):
        return (
            f"{self.retailer.name} - {self.swatch.manufacturer.name}"
            f" {self.swatch.color_name} {self.swatch.filament_type.name}"
        )


class GenericFilamentType(models.Model):
    """
    This is to keep track of the basics: PLA, ABS, etc. Searching by type is
    performed off of these generic types.
    """

    name = models.CharField(max_length=24, default="PLA")
    slug = models.SlugField(max_length=24, null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super(GenericFilamentType, self).save(*args, **kwargs)

    def __str__(self):
        return self.name


class FilamentType(models.Model):
    """
    This is for the specialty subtypes: PLA2, HTPLA, etc. Both of those are
    still PLAs, so we want them to be included when searching by PLA.
    """

    name = models.CharField(max_length=50, default="PLA")
    hot_end_temp = models.IntegerField(default=205)
    bed_temp = models.IntegerField(default=60)
    parent_type = models.ForeignKey(
        GenericFilamentType, blank=True, null=True, on_delete=models.SET_NULL
    )

    def __str__(self):
        return self.name


class GenericFile(models.Model):
    """
    Used for storing files like PDFs so that I can link to them from
    other parts of the site. This is mostly used to power the welcome
    experience images.
    """

    name = models.CharField(max_length=30, null=True, blank=True)
    file = models.FileField()
    alt_text = models.TextField(null=True, blank=True)

    def __str__(self):
        return f"{self.name} - {self.file.name}" if self.name else self.file.name


class Pantone(models.Model, DistanceMixin):
    CATEGORIES = [
        "Fashion and Interior Designers",
        "Industrial Designers",
        "Graphic Designers",
    ]

    code = models.CharField(max_length=48)
    name = models.CharField(max_length=250, null=True, blank=True)
    rgb_r = models.IntegerField()
    rgb_g = models.IntegerField()
    rgb_b = models.IntegerField()
    lab_l = models.FloatField(null=True, blank=True)
    lab_a = models.FloatField(null=True, blank=True)
    lab_b = models.FloatField(null=True, blank=True)
    hex_color = models.CharField(max_length=6, null=True, blank=True)
    category = models.CharField(max_length=30)

    def __str__(self):
        return self.code


class PantonePMS(models.Model, DistanceMixin):
    """Shortened version of the most common graphic designers colors.

    These are the colors that are likely to appear in Photoshop, for example.
    """

    code = models.CharField(max_length=48)
    rgb_r = models.IntegerField()
    rgb_g = models.IntegerField()
    rgb_b = models.IntegerField()
    lab_l = models.FloatField(null=True, blank=True)
    lab_a = models.FloatField(null=True, blank=True)
    lab_b = models.FloatField(null=True, blank=True)
    hex_color = models.CharField(max_length=6, null=True, blank=True)

    def __str__(self):
        return self.code


class RAL(models.Model, DistanceMixin):
    CATEGORIES = ["RAL Classic", "RAL Effect", "RAL Design System+"]

    code = models.CharField(max_length=48)
    name = models.CharField(max_length=250, null=True, blank=True)
    rgb_r = models.IntegerField()
    rgb_g = models.IntegerField()
    rgb_b = models.IntegerField()
    lab_l = models.FloatField(null=True, blank=True)
    lab_a = models.FloatField(null=True, blank=True)
    lab_b = models.FloatField(null=True, blank=True)
    hex_color = models.CharField(max_length=6, null=True, blank=True)
    category = models.CharField(max_length=30)

    def __str__(self):
        return self.code


class UserSubmittedTD(models.Model):
    swatch = models.ForeignKey("Swatch", on_delete=models.CASCADE)
    td = models.FloatField()
    # todo: if the same ip address submits again for the same swatch,
    #  update the previously stored value instead of storing another one.
    ip = models.GenericIPAddressField(null=True, blank=True)
    date_added = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{str(self.swatch)} - {self.td}"


class Swatch(models.Model, DistanceMixin, CSSMixin):
    """
    The swatch model is used to keep track of two states of swatch;
    if the swatch is unpublished, then it's treated as a swatch
    in inventory, probably not printed yet, but ready to add.

    If it's published, then it's ready to go and visible on the homepage.
    """

    WHITE = "WHT"
    BLACK = "BLK"
    RED = "RED"
    GREEN = "GRN"
    YELLOW = "YLW"
    BLUE = "BLU"
    BROWN = "BRN"
    PURPLE = "PPL"
    PINK = "PNK"
    ORANGE = "RNG"
    GREY = "GRY"
    TRANSLUCENT = "TRN"

    BASE_COLOR_OPTIONS = [
        (WHITE, "White"),
        (BLACK, "Black"),
        (RED, "Red"),
        (GREEN, "Green"),
        (YELLOW, "Yellow"),
        (BLUE, "Blue"),
        (BROWN, "Brown"),
        (PURPLE, "Purple"),
        (PINK, "Pink"),
        (ORANGE, "Orange"),
        (GREY, "Grey"),
        (TRANSLUCENT, "Translucent"),
    ]

    BASE_COLOR_IDS = [i[0] for i in BASE_COLOR_OPTIONS]
    BASE_COLOR_SLUGS = [slugify(i[1]).lower() for i in BASE_COLOR_OPTIONS]

    STEP_OPTIONS = [16, 32, 48, 64, 80, 96, 112, 128]

    manufacturer = models.ForeignKey(
        Manufacturer, on_delete=models.CASCADE, null=True, blank=True
    )
    color_name = models.CharField(max_length=240)

    # PLA, PETG, etc.
    filament_type = models.ForeignKey(
        FilamentType, on_delete=models.CASCADE, null=True, blank=True
    )

    color_parent = models.CharField(
        max_length=3,
        choices=BASE_COLOR_OPTIONS,
        null=True,
        blank=True,
        default=WHITE,
    )

    alt_color_parent = models.CharField(
        max_length=3,
        choices=BASE_COLOR_OPTIONS,
        null=True,
        blank=True,
    )

    # full size images
    image_front = models.ImageField(null=True, blank=True)
    image_back = models.ImageField(null=True, blank=True)
    image_other = models.ImageField(null=True, blank=True)
    image_opengraph = models.ImageField(null=True, blank=True)

    rebuild_long_way = models.BooleanField(
        default=False,
        help_text=(
            "Regenerate the color information using the long way for increased"
            " accuracy."
        ),
    )
    regenerate_info = models.BooleanField(
        default=False, help_text="Rebuild all the information related to this swatch."
    )

    published = models.BooleanField(
        default=True, help_text="Is the swatch visible on the homepage?"
    )
    donated_by = models.CharField(max_length=240, null=True, blank=True)

    date_added = models.DateTimeField(default=timezone.now)
    date_published = models.DateTimeField(null=True, blank=True)
    last_cache_update = models.DateTimeField(
        default=timezone.datetime(year=1969, month=1, day=1, tzinfo=UTC)
    )
    notes = models.TextField(max_length=4000, null=True, blank=True)
    amazon_purchase_link = models.URLField(null=True, blank=True, max_length=2000)
    mfr_purchase_link = models.URLField(null=True, blank=True, max_length=2000)
    slug = models.SlugField(max_length=400, null=True, blank=True)
    td = models.FloatField(null=True, blank=True)

    complement = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="complement_swatch",
    )
    analogous_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="analogous_one_swatch",
    )
    analogous_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="analogous_two_swatch",
    )

    triadic_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triadic_one_swatch",
    )
    triadic_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triadic_two_swatch",
    )

    split_complement_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="split_complement_one_swatch",
    )
    split_complement_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="split_complement_two_swatch",
    )

    tetradic_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tetradic_one_swatch",
    )
    tetradic_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tetradic_two_swatch",
    )
    tetradic_3 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="tetradic_three_swatch",
    )

    square_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="square_one_swatch",
    )
    square_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="square_two_swatch",
    )
    square_3 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="square_three_swatch",
    )
    closest_1 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="closest_one_swatch",
    )
    closest_2 = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="closest_two_swatch",
    )
    hex_color = models.CharField(
        max_length=6, blank=True, verbose_name="Measured hex value"
    )
    lab_l = models.FloatField(null=True, blank=True)
    lab_a = models.FloatField(null=True, blank=True)
    lab_b = models.FloatField(null=True, blank=True)

    # used to handle duplicate swatches
    replaced_by = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="replaced",
    )

    # !!!!!!!!!!!!!!!!!!!!!!!!
    # DO NOT PUT ANYTHING IN THESE FIELDS!
    # They are computed and added automatically!

    # This is treated as a flag to mark whether this is a converted
    # value from RGB or if this is something we've measured ourselves.
    # TODO: once we've measured everything, we can remove this field.
    computed_lab = models.BooleanField(default=False)

    card_img_jpeg = models.ImageField(
        upload_to="card_img",
        blank=True,
        null=True,
        verbose_name="DO NOT ADD! Computed card original",
    )
    card_img = models.ImageField(
        blank=True, verbose_name="DO NOT ADD! Computed Card Image"
    )

    rgb_r = models.IntegerField(null=True, blank=True)
    rgb_g = models.IntegerField(null=True, blank=True)
    rgb_b = models.IntegerField(null=True, blank=True)

    closest_pantone_1 = models.ForeignKey(
        Pantone,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pantone_1",
        verbose_name="Computed Pantone 'Fashion and Interior Designers' color",
    )
    closest_pantone_2 = models.ForeignKey(
        Pantone,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pantone_2",
        verbose_name="Computed Pantone 'Industrial Designers' color",
    )
    closest_pantone_3 = models.ForeignKey(
        Pantone,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pantone_3",
        verbose_name="Computed Pantone 'Graphic Designers' color",
    )
    closest_ral_1 = models.ForeignKey(
        RAL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ral_1",
        verbose_name="Computed RAL Classic color",
    )
    closest_ral_2 = models.ForeignKey(
        RAL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ral_2",
        verbose_name="Computed RAL Effect color",
    )
    closest_ral_3 = models.ForeignKey(
        RAL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ral_3",
        verbose_name="Computed RAL Design System+ color",
    )
    closest_pms_1 = models.ForeignKey(
        PantonePMS,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pms_1",
        verbose_name="Computed Pantone PMS color 1",
    )
    closest_pms_2 = models.ForeignKey(
        PantonePMS,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pms_2",
        verbose_name="Computed Pantone PMS color 2",
    )
    closest_pms_3 = models.ForeignKey(
        PantonePMS,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pms_3",
        verbose_name="Computed Pantone PMS color 3",
    )

    tags = TaggableManager(blank=True)
    # have this been uploaded as a new swatch and been posted yet?
    posted_to_social_media = models.BooleanField(default=False)

    # !!!!!!!!!!!!!!!!!!!!!!!!

    @property
    def human_readable_date(self) -> str:
        format = "%b %d, %Y"
        if self.date_published:
            return self.date_published.strftime(format)
        else:
            return self.date_added.strftime(format)

    def get_td(self) -> float | None:
        if self.usersubmittedtd_set.all():
            tds: list[float] = list(
                self.usersubmittedtd_set.all().values_list("td", flat=True)
            )
            if self.td:
                tds.append(self.td)
            if len(tds) >= 3:
                tds = sorted(tds)
                tds = tds[1:-1]
            return sum([i for i in tds]) / len(tds)
        if self.td:
            return self.td
        return None

    def get_lab_str(self):
        if self.lab_l and self.lab_a and self.lab_b and not self.computed_lab:
            return (
                f"L* {round(self.lab_l, 2)},"
                f" a* {round(self.lab_a, 2)},"
                f" b* {round(self.lab_b, 2)}"
            )

    def get_td_range(self) -> tuple[float, float] | None:
        tds: list[float] = list(
            self.usersubmittedtd_set.all().values_list("td", flat=True)
        )
        if not tds:
            tds = []
        if self.td:
            tds.append(self.td)
        if len(tds) == 0:
            return None
        elif len(tds) == 1:
            return tds[0], tds[0]
        elif len(tds) == 2:
            tds = sorted(tds)
            return min(tds), max(tds)

        tds = sorted(tds)
        tds = tds[1:-1]
        if len(tds) > 1:
            return min(tds), max(tds)
        return tds[0], tds[0]

    def get_rgb(self, hex: str) -> Tuple[int, ...]:
        return tuple(int(hex[i : i + 2], 16) for i in (0, 2, 4))

    def get_hex(self, rgb: tuple) -> str:
        return "{R}{G}{B}".format(
            R="%0.2X" % int(rgb[0]), G="%0.2X" % int(rgb[1]), B="%0.2X" % int(rgb[2])
        )

    def get_lab_from_self(self):
        # intermediate step while we transition to full measured LAB color
        if not self.lab_a:
            return convert_color(
                sRGBColor(*self.get_rgb(self.hex_color), is_upscaled=True), LabColor
            )
        return LabColor(self.lab_l, self.lab_a, self.lab_b, OBSERVER_ANGLE, ILLUMINANT)

    def rgb_hilo(self, a: int, b: int, c: int) -> int:
        # courtesy of https://stackoverflow.com/a/40234924
        if c < b:
            b, c = c, b
        if b < a:
            a, b = b, a
        if c < b:
            b, c = c, b
        return a + c

    def _save_image(self, i, image_type: str) -> str:
        # https://stackoverflow.com/a/24380132
        output = BytesIO()
        i.save(output, format="JPEG", quality=75)
        output.seek(0)
        filename = default_storage.save(
            f"{self.slug}-{image_type}.jpg", ContentFile(output.read())
        )
        return filename

    def crop_and_save_images(self) -> None:
        try:
            # first let's see if we even need to work on it
            this = Swatch.objects.get(id=self.id)
            if this.image_front != self.image_front:
                this.image_front.delete(save=False)
        except:
            pass

        # Process:
        #
        # Take the front image and crop it twice. The first time for the card image,
        # the second time for the regular front image.
        #
        # Take the card image file, create a thumbnail, save the thumbnail to disk,
        # then add that file to the self.card_img attribute.

        # card image
        # x = y * 3.218
        card_image_x = 2613
        card_image_y = 812

        # regular front/back image
        # x = y * 1.3333
        main_image_x = 2740
        main_image_y = 2056

        image = Img.open(self.image_front)
        back_image = Img.open(self.image_back)
        card_image_x_offset = -30  # px
        card_image_y_offset = -50  # px
        img_card = image.crop(
            (
                int((image.width - card_image_x) / 2 + card_image_x_offset),
                int((image.height - card_image_y) / 2 + card_image_y_offset),
                int(
                    card_image_x
                    + (image.width - card_image_x) / 2
                    + card_image_x_offset
                ),
                int(
                    card_image_y
                    + (image.height - card_image_y) / 2
                    + card_image_y_offset
                ),
            )
        )
        main_image_x_offset = -40
        main_image_y_offset = 0

        main_image_crop_dimensions = (
            int((image.width - main_image_x) / 2 + main_image_x_offset),
            int((image.height - main_image_y) / 2 + main_image_y_offset),
            int(main_image_x + (image.width - main_image_x) / 2 + main_image_x_offset),
            int(main_image_y + (image.height - main_image_y) / 2 + main_image_y_offset),
        )
        img_front = image.crop(main_image_crop_dimensions)
        img_back = back_image.crop(main_image_crop_dimensions)

        filename_card = self._save_image(img_card, "card")
        filename_front = self._save_image(img_front, "front")
        filename_back = self._save_image(img_back, "back")

        path = os.path.join(settings.MEDIA_ROOT, filename_card)
        self.card_img_jpeg = ImageFile(open(path, "rb"))
        self.card_img_jpeg.name = filename_card

        path = os.path.join(settings.MEDIA_ROOT, filename_front)
        self.image_front = ImageFile(open(path, "rb"))
        self.image_front.name = filename_front

        path = os.path.join(settings.MEDIA_ROOT, filename_back)
        self.image_back = ImageFile(open(path, "rb"))
        self.image_back.name = filename_back

        image = Img.open(self.card_img_jpeg)
        image.thumbnail((288, 288), Img.Resampling.LANCZOS)

        filename = self._save_image(image, "thumb")

        path = os.path.join(settings.MEDIA_ROOT, filename)
        self.card_img = ImageFile(open(path, "rb"))
        self.card_img.name = filename

    def create_local_dev_images(self):
        front_masks = [
            "swatch_front_mask.png",
            "swatch_front_mask_2.png",
            "swatch_front_mask_3.png",
        ]
        back_masks = [
            "swatch_back_mask.png",
            "swatch_back_mask_2.png",
            "swatch_back_mask_3.png",
        ]
        mask_path = settings.BASE_DIR / Path("..") / Path("extras")

        front_mask = Img.open(os.path.join(mask_path, random.choice(front_masks)))
        front_img = Img.new("RGBA", front_mask.size, f"#{self.hex_color}")
        front_img.paste(front_mask, (0, 0), front_mask)
        front_img = front_img.convert("RGB")
        front_img_filename = self._save_image(front_img, "front")
        path = os.path.join(settings.MEDIA_ROOT, front_img_filename)
        self.image_front = ImageFile(open(path, "rb"))
        self.image_front.name = front_img_filename

        back_mask = Img.open(os.path.join(mask_path, random.choice(back_masks)))
        back_img = Img.new("RGBA", back_mask.size, f"#{self.hex_color}")
        back_img.paste(back_mask, (0, 0), back_mask)
        back_img = back_img.convert("RGB")
        back_img_filename = self._save_image(back_img, "back")
        path = os.path.join(settings.MEDIA_ROOT, back_img_filename)
        self.image_back = ImageFile(open(path, "rb"))
        self.image_back.name = back_img_filename

        self.crop_and_save_images()

    def create_opengraph_image(self, *args, **kwargs):
        hti = Html2Image(
            browser="chrome",
            size=(760, 400),
            output_path=".",
            custom_flags=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-gpu",
                "--screen-info={1600x1200}",
                "--window-size=760x400",
                "--virtual-time-budget=500",
            ],
            temp_path=".",
        )

        filename = f"{self.id}-opengraph.png"
        base_domain = (
            "http://localhost:8000" if settings.DEBUG else "https://filamentcolors.xyz"
        )
        # Build the opengraph URL directly and prefer a stable identifier (ID) when available
        og_path = reverse(
            "opengraph_card",
            kwargs={"swatch_id": str(self.id) if self.id else self.slug},
        )
        file_path = hti.screenshot(url=base_domain + og_path, save_as=filename)[0]
        self.image_opengraph = ImageFile(open(file_path, "rb"))
        self.image_opengraph.name = os.path.relpath(
            os.path.join(settings.MEDIA_ROOT, file_path)
        )
        os.unlink(file_path)

    def get_opengraph_image(self):
        # this is only to tide us over until we create all the proper images
        if self.image_opengraph:
            return self.image_opengraph.url
        # The object that we're currently working with may have been modified
        # due to the custom library rendering, so it's not safe to save it.
        # Reload the object from disk and then generate the opengraph image,
        # then save that version.
        this = Swatch.objects.get(id=self.id)
        try:
            this.create_opengraph_image()
            this.save()
        except FileNotFoundError:
            # It got triggered twice. There is a race condition when creating
            # new images where it's possible that the first one will remove
            # the image before the second call finishes, which will result
            # in a FileNotFoundError. In this case, we just want to wait a
            # small bit for the first call to finish, then refresh from the
            # db and pull the value the first call wrote. This only has a
            # chance of happening on a swatch that doesn't yet have an
            # opengraph image, so having this happen should be extremely rare.
            time.sleep(0.3)
            return Swatch.objects.get(id=self.id).image_opengraph.url
        return this.image_opengraph.url

    def get_closest_color_swatch(
        self, library: Union[QuerySet, List], lab: tuple | LabColor
    ):
        """Get a swatch that fits with progressively less-strict clamps."""
        for step_option in self.STEP_OPTIONS:
            if result := self._get_closest_color(library, lab=lab, step=step_option):
                return result

    def get_closest_third_party_color(self, model, category=None, queryset=None):
        """Get a swatch that fits with progressively less-strict clamps."""
        self_color = self.get_lab_from_self()
        queryset = queryset if queryset else model.objects.all()
        extra_args = {"category": category} if category else None

        for step_option in self.STEP_OPTIONS:
            if result := self._get_closest_color(
                queryset,
                lab=self_color,
                step=step_option,
                extra_args=extra_args,
            ):
                return result

    def _get_closest_color(
        self, queryset, step: int, lab: tuple | LabColor = None, extra_args: dict = None
    ):
        """Takes in either Pantone or RAL, then returns the matching element.
        Operates in LAB space for distance; uses sRGB only for initial DB filtering.
        """
        distance_dict = {}

        if not extra_args:
            extra_args = {}

        # Determine target LAB
        if lab is None:
            target_lab = self.get_lab_from_self()
        else:
            target_lab = (
                lab
                if isinstance(lab, LabColor)
                else LabColor(lab[0], lab[1], lab[2], OBSERVER_ANGLE, ILLUMINANT)
            )

        # Convert to sRGB for the initial clamp (0..255 upscaled)
        # target_srgb = convert_color(target_lab, sRGBColor)
        # rgb = target_srgb.get_upscaled_value_tuple()

        if isinstance(queryset, QuerySet):
            options = queryset.filter(
                **extra_args,
                lab_l__gt=max(target_lab.lab_l - step, 0),
                lab_l__lt=min(target_lab.lab_l + step, 100),
                lab_a__gt=max(target_lab.lab_a - step, -127),
                lab_a__lt=min(target_lab.lab_a + step, 128),
                lab_b__gt=max(target_lab.lab_b - step, -127),
                lab_b__lt=min(target_lab.lab_b + step, 128),
            )
        else:
            options = [
                obj
                for obj in queryset
                if (
                    all(getattr(obj, k) == v for k, v in extra_args.items())
                    if extra_args
                    else True
                )
                and max(target_lab.lab_l - step, 0) < obj.lab_l < min(target_lab.lab_l + step, 100)
                and max(target_lab.lab_a - step, -127) < obj.lab_a < min(target_lab.lab_a + step, 128)
                and max(target_lab.lab_b - step, -127) < obj.lab_b < min(target_lab.lab_b + step, 128)
            ]
        for option in options:
            possible_lab = LabColor(
                option.lab_l, option.lab_a, option.lab_b, OBSERVER_ANGLE, ILLUMINANT
            )
            distance = delta_e_cie2000(target_lab, possible_lab)
            distance_dict.update({option: distance})

        distance_dict = {
            i: distance_dict[i] for i in distance_dict if distance_dict[i] is not None
        }
        sorted_distance_list = sorted(distance_dict.items(), key=lambda kv: kv[1])
        try:
            return sorted_distance_list[0][0]
        except IndexError:
            return None

    def generate_closest_pantone(self):
        fields = ["closest_pantone_1", "closest_pantone_2", "closest_pantone_3"]
        for index, category in enumerate(Pantone.CATEGORIES):
            setattr(
                self,
                fields[index],
                self.get_closest_third_party_color(Pantone, category),
            )

    def generate_closest_ral(self):
        fields = ["closest_ral_1", "closest_ral_2", "closest_ral_3"]
        for index, category in enumerate(RAL.CATEGORIES):
            setattr(
                self, fields[index], self.get_closest_third_party_color(RAL, category)
            )

    def generate_closest_pms(self):
        fields = ["closest_pms_1", "closest_pms_2", "closest_pms_3"]
        qs = PantonePMS.objects.all()

        for index in range(3):
            result = self.get_closest_third_party_color(PantonePMS, queryset=qs)
            qs = qs.exclude(id=result.id)
            setattr(self, fields[index], result)

    def update_complement_swatch(self, l):
        complement = Color(self.hex_color).complementary()[1]
        complement = sRGBColor.new_from_rgb_hex(str(complement))
        complement_lab = convert_color(complement, LabColor)

        self.complement = self.get_closest_color_swatch(l, complement_lab)

    def update_analogous_swatches(self, l):
        analogous = Color(self.hex_color).analagous()
        a_1 = sRGBColor.new_from_rgb_hex(str(analogous[1]))
        a_2 = sRGBColor.new_from_rgb_hex(str(analogous[2]))

        self.analogous_1 = self.get_closest_color_swatch(
            l, convert_color(a_1, LabColor)
        )
        self.analogous_2 = self.get_closest_color_swatch(
            l, convert_color(a_2, LabColor)
        )

    def update_triadic_swatches(self, l):
        triadic = Color(self.hex_color).triadic()
        t_1 = sRGBColor.new_from_rgb_hex(str(triadic[1]))
        t_2 = sRGBColor.new_from_rgb_hex(str(triadic[2]))

        self.triadic_1 = self.get_closest_color_swatch(l, convert_color(t_1, LabColor))
        self.triadic_2 = self.get_closest_color_swatch(l, convert_color(t_2, LabColor))

    def update_split_complement_swatches(self, l):
        split_c = Color(self.hex_color).split_complementary()
        s_1 = sRGBColor.new_from_rgb_hex(str(split_c[1]))
        s_2 = sRGBColor.new_from_rgb_hex(str(split_c[2]))

        self.split_complement_1 = self.get_closest_color_swatch(
            l, convert_color(s_1, LabColor)
        )
        self.split_complement_2 = self.get_closest_color_swatch(
            l, convert_color(s_2, LabColor)
        )

    def update_tetradic_swatches(self, l):
        tetradic = Color(self.hex_color).tetradic()
        t_1 = sRGBColor.new_from_rgb_hex(str(tetradic[1]))
        t_2 = sRGBColor.new_from_rgb_hex(str(tetradic[2]))
        t_3 = sRGBColor.new_from_rgb_hex(str(tetradic[3]))

        self.tetradic_1 = self.get_closest_color_swatch(l, convert_color(t_1, LabColor))
        self.tetradic_2 = self.get_closest_color_swatch(l, convert_color(t_2, LabColor))
        self.tetradic_3 = self.get_closest_color_swatch(l, convert_color(t_3, LabColor))

    def update_square_swatches(self, l):
        square = Color(self.hex_color).square()
        s_1 = sRGBColor.new_from_rgb_hex(str(square[1]))
        s_2 = sRGBColor.new_from_rgb_hex(str(square[2]))
        s_3 = sRGBColor.new_from_rgb_hex(str(square[3]))

        self.square_1 = self.get_closest_color_swatch(l, convert_color(s_1, LabColor))
        self.square_2 = self.get_closest_color_swatch(l, convert_color(s_2, LabColor))
        self.square_3 = self.get_closest_color_swatch(l, convert_color(s_3, LabColor))

    def update_closest_swatches(self, l):
        own_lab = self.get_lab_from_self()
        l = l.exclude(pk=self.pk)

        self.closest_1 = self.get_closest_color_swatch(l, own_lab)
        if not self.closest_1:
            # correct for an empty library during testing and dev work
            self.closest_1 = self

        l = l.exclude(pk=self.closest_1.pk)
        self.closest_2 = self.get_closest_color_swatch(l, own_lab)
        if not self.closest_2:
            self.closest_2 = self

    def refresh_cache_if_needed(self) -> None:
        """Synchronously repair stale default matches when a detail page needs them."""
        from filamentcolors.tasks import refresh_swatch_cache

        if refresh_swatch_cache(self):
            self.refresh_from_db()

    def update_all_color_matches(
        self, library: QuerySet, include_third_party=False
    ) -> None:
        # NOTE: This does not save to the database!!! This is deliberate -
        # we only want to save it if we're updating the defaults. Otherwise,
        # this allows us to modify the defaults out of any given library, built
        # from the settings that the end user has requested.
        self.update_complement_swatch(library)
        self.update_analogous_swatches(library)
        self.update_triadic_swatches(library)
        self.update_split_complement_swatches(library)
        self.update_tetradic_swatches(library)
        self.update_square_swatches(library)
        self.update_closest_swatches(library)
        if include_third_party:
            self.generate_closest_ral()
            self.generate_closest_pantone()
            self.generate_closest_pms()

    def is_available(self):
        return any([self.amazon_purchase_link, self.mfr_purchase_link])

    def get_closest_swatch_from_hex(self, hex: str):
        # This is a helper function designed to be called from the command line.
        # Should return the closest element to a given hex string.
        color_to_match = convert_color(sRGBColor.new_from_rgb_hex(hex), LabColor)
        l = Swatch.objects.filter(published=True)
        return self.get_closest_color_swatch(l, color_to_match)

    def regenerate_all(self, library: QuerySet = None):
        if library:
            # this should only run when we pass a queryset in, otherwise
            # just handle the things that we can directly access easily
            self.update_all_color_matches(library)
        self.set_rgb_from_lab()
        self.generate_closest_ral()
        self.generate_closest_pantone()
        self.generate_closest_pms()

    def update_affiliate_links(self):
        """
        Forcibly update the urls attached to a swatch with aff info.

        There's one confusing piece in here; python's urllib marks 'params' as
        something that looks like it's related to filesystems. Either way, it's
        not a syntax I'm familiar with, and none of the examples in the docs
        actually show it used. In the Manufacturer model, we use 'param' to refer
        to the query string parameter, which is known as the `query` object from
        urllib. Fun times for everyone.
        """
        # all of our short links start with `amzn.to`, so that's an easy check
        if amazonlink := self.amazon_purchase_link:
            if "amzn.to" not in amazonlink and len(amazonlink) > 26:
                if "tag=fil" not in amazonlink:
                    scheme, netloc, path, query, fragment = urlsplit(amazonlink)
                    if query:
                        query = query.split("&")
                        query.append("tag=filamentcol0c-20")
                        query = "&".join(query)
                    else:
                        query = "tag=filamentcol0c-20"
                    # we have no 'params' in this url, so pass an empty string
                    self.amazon_purchase_link = urlunparse(
                        (scheme, netloc, path, "", query, fragment)
                    )
        if (
            param := self.manufacturer.affiliate_url_param
        ) and not self.manufacturer.awin_affiliate_id:
            if mfr_url := self.mfr_purchase_link:
                param = param.strip("&")
                pieces_to_add = []
                for param_part in param.strip("&?").split("&"):
                    param_part = param_part.split("=")
                    if param_part[0] not in mfr_url and param_part[1] not in mfr_url:
                        pieces_to_add.append(f"{param_part[0]}={param_part[1]}")
                scheme, netloc, path, query, fragment = urlsplit(mfr_url)
                if query:
                    query = query.split("&")
                    query.extend(pieces_to_add)
                    query = "&".join(query)
                else:
                    query = "&".join(pieces_to_add)
                self.mfr_purchase_link = urlunparse(
                    (scheme, netloc, path, "", query, fragment)
                )

        if param := self.manufacturer.awin_affiliate_id:
            base_url = "https://www.awin1.com/cread.php"
            if self.mfr_purchase_link and base_url not in self.mfr_purchase_link:
                params = {
                    "awinmid": param,
                    "awinaffid": settings.AWIN_AFFID,
                    "ued": self.mfr_purchase_link,
                }
                self.mfr_purchase_link = (
                    f"{base_url}?{urlencode(params, quote_via=urlquote)}"
                )

        for location in self.purchaselocation_set.all():
            if location.url is None or location.url == "":
                continue
            if param := location.retailer.affiliate_url_param:
                param = param.strip("&").split("=")
                if param[0] not in location.url and param[1] not in location.url:
                    scheme, netloc, path, query, fragment = urlsplit(location.url)
                    if query:
                        query = query.split("&")
                        query.append(f"{param[0]}={param[1]}")
                        query = "&".join(query)
                    else:
                        query = f"{param[0]}={param[1]}"
                    location.url = urlunparse(
                        (scheme, netloc, path, "", query, fragment)
                    )
                location.save()

    def get_color_id_from_slug_or_id(self, slug_or_id: str) -> str:
        slug_or_id = slug_or_id.upper()
        if slug_or_id in self.BASE_COLOR_IDS:
            return slug_or_id

        slug_or_id = slug_or_id.lower()
        if slug_or_id in self.BASE_COLOR_SLUGS:
            return self.BASE_COLOR_IDS[self.BASE_COLOR_SLUGS.index(slug_or_id)]

        raise UnknownSlugOrID

    def set_slug(self):
        # Just clobber what was there before. We need to fix the broken urls
        # that end in `-none`
        self.slug = slugify(
            f"{self.manufacturer.slug} {self.color_name} {self.filament_type.name} {self.id}"
        )

    def _set_rgb_from_hex(self):
        # for testing only
        rgb = self.get_rgb(self.hex_color)
        self.rgb_r = rgb[0]
        self.rgb_g = rgb[1]
        self.rgb_b = rgb[2]

    def _set_lab_from_rgb(self):
        # for testing only
        color = convert_color(
            sRGBColor(self.rgb_r, self.rgb_g, self.rgb_b, is_upscaled=True), LabColor
        )
        color.set_illuminant(ILLUMINANT)
        color.set_observer(OBSERVER_ANGLE)
        self.lab_l = color.lab_l
        self.lab_a = color.lab_a
        self.lab_b = color.lab_b

    def set_rgb_from_lab(self):
        # Not everything has lab yet, but if lab exists, use it.
        if not self.lab_l or not self.lab_a or not self.lab_b:
            # old-style swatches start with a hex color, so we can safely
            # assume that it exists
            rgb = self.get_rgb(self.hex_color)
            self.rgb_r = rgb[0]
            self.rgb_g = rgb[1]
            self.rgb_b = rgb[2]
        else:
            color = convert_color(
                LabColor(
                    self.lab_l, self.lab_a, self.lab_b, OBSERVER_ANGLE, ILLUMINANT
                ),
                sRGBColor,
            )
            rgb: tuple = color.get_upscaled_value_tuple()
            # When converting measured LAB into sRGB, it can rarely result in
            # invalid RGB colors that are too intense to display properly.
            # In this case, we should clamp each of the values to ensure that
            # we will always end up with a valid hex color.
            clamped_rgb: tuple[int, int, int] = (
                int(clamp(rgb[0], 0, 255)),
                int(clamp(rgb[1], 0, 255)),
                int(clamp(rgb[2], 0, 255)),
            )
            self.hex_color = self.get_hex(clamped_rgb)
            self.rgb_r = clamped_rgb[0]
            self.rgb_g = clamped_rgb[1]
            self.rgb_b = clamped_rgb[2]

    def check_for_loop(self):
        # https://en.wikipedia.org/wiki/Cycle_detection#Floyd's_tortoise_and_hare
        tortoise = hare = self

        while True:
            tortoise = tortoise.replaced_by

            if not hare.replaced_by:
                return False

            hare = hare.replaced_by.replaced_by

            if not tortoise or not hare:
                return False

            if tortoise == hare:
                return True

    def save(self, *args, **kwargs):
        skip_asset_generation = kwargs.pop("skip_asset_generation", False)
        rebuild_matches = False
        database = kwargs.get("using") or self._state.db
        should_enqueue_cache_refresh = self.published and (
            self._state.adding
            or not Swatch.objects.using(database)
            .filter(pk=self.pk, published=True)
            .exists()
        )
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "published" not in update_fields:
            should_enqueue_cache_refresh = False

        def enqueue_cache_refresh_after_commit():
            if not should_enqueue_cache_refresh:
                return

            def enqueue_cache_refresh():
                from django_q.tasks import async_task

                async_task(
                    "filamentcolors.tasks.refresh_published_swatch_caches",
                    task_name="Published swatch cache refresh",
                )

            transaction.on_commit(enqueue_cache_refresh, using=database)

        if self.replaced_by:
            if self.replaced_by.id == self.id:
                raise ValueError("Cannot reference self.")
            if not self.replaced_by.published:
                raise ValueError("Cannot reference a non-published swatch.")
            if self.check_for_loop():
                raise ForeignKeyLoop("Reference loop detected, aborting save.")

        if self.regenerate_info:
            # The joys of using flags on the models themselves. Because
            # this is only triggered from the admin panel, we treat it
            # like a button. If it's pushed, we do stuff. We have to reset
            # regenerate_info back to false before we save the model,
            # otherwise it will get stuck like that and the tweet will
            # never fire.
            if not self.card_img:
                self.crop_and_save_images()
                self.create_opengraph_image()
            self.regenerate_all()
            self.regenerate_info = False
            rebuild_matches = True

        if self.rebuild_long_way:
            self.regenerate_all()
            self.rebuild_long_way = False
            rebuild_matches = True

        if rebuild_matches:
            self.update_all_color_matches(Swatch.objects.filter(published=True))

        if skip_asset_generation:
            self.set_slug()
            super(Swatch, self).save(*args, **kwargs)
            enqueue_cache_refresh_after_commit()
            return

        if self.card_img or not self.published:
            # we already have a card image, so save everything and abort.

            # This will create a malformed url for inventory swatches, but it
            # will get corrected when the swatch is published. See #142 for
            # more information.
            self.set_slug()
            super(Swatch, self).save(*args, **kwargs)
            enqueue_cache_refresh_after_commit()
            return
        else:
            # For newly published swatches without prebuilt assets, persist first
            # to ensure we have a valid ID, then generate assets that depend on it.
            # Wrap in a transaction to avoid exposing a published row without assets.
            with transaction.atomic():
                super(Swatch, self).save(*args, **kwargs)

                self.set_slug()
                # Now that a slug exists (and ID is assigned), generate images
                self.crop_and_save_images()
                self.regenerate_all()
                # Create OpenGraph image after the transaction commits so the route is visible
                swatch_id = self.id

                def _create_opengraph_after_commit():
                    swatch = Swatch.objects.filter(id=swatch_id).first()
                    if not swatch or swatch.image_opengraph:
                        return
                    swatch.create_opengraph_image()
                    swatch.save(
                        update_fields=["image_opengraph"],
                        skip_asset_generation=True,
                    )

                transaction.on_commit(_create_opengraph_after_commit)
                self.update_affiliate_links()

                # Persist generated assets and derived fields
                safe_kwargs = {k: v for k, v in kwargs.items() if k != "force_insert"}
                super(Swatch, self).save(*args, **safe_kwargs)
                enqueue_cache_refresh_after_commit()

    def __str__(self):
        try:
            mfr = self.manufacturer.name
        except:
            mfr = "NOT ADDED"

        try:
            ft = self.filament_type.name
        except:
            ft = "NOT ADDED"
        return f"{mfr} - {self.color_name} {ft} ({self.id})"

    def get_absolute_url(self):
        return reverse("swatchdetail", args=(self.slug,))

    class Meta:
        verbose_name_plural = "swatches"


class SocialLink(models.Model):
    VARIANTS = (
        ("success", "success"),
        ("danger", "danger"),
        ("warning", "warning"),
        ("info", "info"),
        ("primary", "primary"),
        ("secondary", "secondary"),
        ("light", "light"),
        ("dark", "dark"),
    )
    variant = models.CharField(max_length=10, choices=VARIANTS, default="primary")
    name = models.CharField(max_length=100)
    url = models.URLField(max_length=2000)
    order = models.IntegerField(
        default=0, help_text="Lower numbers will be shown first."
    )
    active = models.BooleanField(
        default=True, help_text="Whether this link should be shown on the links page."
    )

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["order", "name"]
