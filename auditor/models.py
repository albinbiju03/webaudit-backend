from django.db import models


class WebsiteAudit(models.Model):
    url = models.URLField(max_length=1000)
    website = models.URLField(max_length=1000, blank=True, default="")
    http_status = models.IntegerField(default=200)
    page_title = models.CharField(max_length=500, blank=True, default="")
    meta_description = models.TextField(blank=True, default="")
    heading_count = models.IntegerField(default=0)
    h1_count = models.IntegerField(default=0)
    image_count = models.IntegerField(default=0)
    images_without_alt = models.IntegerField(default=0)
    link_count = models.IntegerField(default=0)

    seo_score = models.IntegerField(default=0)
    technical_seo_score = models.IntegerField(default=0)
    accessibility_score = models.IntegerField(default=0)
    security_score = models.IntegerField(default=0)
    performance_score = models.IntegerField(default=0)
    overall_score = models.IntegerField(default=0)

    title_length = models.IntegerField(default=0)
    description_length = models.IntegerField(default=0)

    recommendations = models.JSONField(default=list, blank=True)
    ai_insights = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.website or self.url} ({self.overall_score}/100)"
