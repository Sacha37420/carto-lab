import json
import math

from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework import generics, status
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response

from django.contrib.gis.geos import GEOSGeometry
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, OpenApiParameter

from .models import Department, Feature, Job, Layer, MeteoCredential, Recipe, UserRecord
from .serializers import (
    DepartmentSerializer, JobSerializer, LayerSerializer, RecipeSerializer,
    UserRecordSerializer,
)
from . import crs as crs_mod
from .geo import LayerImportError, import_layer
from . import processing
from . import indicators as ind_mod
from . import choropleth as choro_mod
from . import secret_store
from . import storage_client
from . import publish as publish_mod
from .tasks import build_meteo_choropleth


class MeView(APIView):
    """
    permission_classes = [IsAuthenticated]
    GET /api/me/
    Retourne l'identité de l'utilisateur authentifié (depuis le JWT + DB).
    Crée un UserRecord à la première visite.
    """

    def get(self, request):
        email    = request.user.email
        username = request.user.username
        groups   = request.user.claims.get('groups', [])

        record, created = UserRecord.objects.get_or_create(
            email=email,
            defaults={'display_name': username},
        )

        return Response({
            'email':        email,
            'username':     username,
            'groups':       groups,
            'display_name': record.display_name,
            'department':   DepartmentSerializer(record.department).data
                            if record.department else None,
            'registered_at': record.registered_at,
            'is_new':        created,
        })


# ──────────────────────────────────────────────────────────────────────────────
# COUCHES — import, catalogue, GeoJSON reprojeté (Features 1, 2, 6)
# ──────────────────────────────────────────────────────────────────────────────
class LayersView(APIView):
    """
    GET  /api/layers/  — catalogue de toutes les couches (Feature 6).
    POST /api/layers/  — import d'un fichier SIG (Feature 1, multipart/form-data).
        champs : file (obligatoire), name (optionnel), source_srid (optionnel,
        force le CRS d'origine si absent des métadonnées).
    """

    parser_classes = [MultiPartParser, FormParser]

    def get(self, request):
        layers = Layer.objects.all()
        return Response(LayerSerializer(layers, many=True, context={'request': request}).data)

    @extend_schema(request={'multipart/form-data': {
        'type': 'object',
        'properties': {
            'file': {'type': 'string', 'format': 'binary'},
            'name': {'type': 'string'},
            'source_srid': {'type': 'integer'},
        },
        'required': ['file'],
    }})
    def post(self, request):
        uploaded = request.FILES.get('file')
        if uploaded is None:
            return Response({'detail': "Champ 'file' manquant."},
                            status=status.HTTP_400_BAD_REQUEST)
        name = request.data.get('name') or uploaded.name
        force_srid = request.data.get('source_srid') or None
        if force_srid is not None:
            try:
                force_srid = crs_mod.validate_srid(force_srid)
            except ValueError as exc:
                return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            layer = import_layer(
                uploaded, name=name, force_srid=force_srid,
                owner_email=getattr(request.user, 'email', ''),
                auth_header=request.headers.get('Authorization', ''),
            )
        except LayerImportError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except storage_client.StorageClientError as exc:
            # Raster : storage injoignable ou en refus. Aucune couche n'est créée.
            return Response({'detail': f'Stockage indisponible : {exc}'},
                            status=status.HTTP_502_BAD_GATEWAY)
        return Response(
            LayerSerializer(layer, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class LayerDetailView(APIView):
    """
    GET    /api/layers/<id>/ — détail d'une couche.
    DELETE /api/layers/<id>/ — suppression (entités en cascade).
    """

    def _get(self, pk):
        try:
            return Layer.objects.get(pk=pk)
        except Layer.DoesNotExist:
            return None

    def get(self, request, pk):
        layer = self._get(pk)
        if layer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(LayerSerializer(layer, context={'request': request}).data)

    def delete(self, request, pk):
        layer = self._get(pk)
        if layer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if layer.raster_path:
            try:
                storage_client.delete(request.headers.get('Authorization', ''), layer.raster_path)
            except storage_client.StorageClientError as exc:
                # La couche est gardée : pas de fichier resté dans storage sans fiche.
                return Response({'detail': f'Stockage indisponible : {exc}'},
                                status=status.HTTP_502_BAD_GATEWAY)
        # Une couche publiée a une copie dans carto_public, servie par
        # pg_featureserv : elle part avec la couche, dans la même transaction.
        # Sans cela la table restait exposée après la suppression, et plus
        # aucune route ne permettait de la retirer (la couche n'existe plus).
        with transaction.atomic():
            if layer.published_qgis or (layer.metadata or {}).get('published'):
                publish_mod.unpublish_layer(layer)
            layer.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class LayerGeoJSONView(APIView):
    """
    GET /api/layers/<id>/geojson/?srid=<epsg>
    Entités d'une couche vectorielle en GeoJSON. Reprojection à la volée vers le
    CRS demandé (défaut 4326) — cœur de la Feature 2 côté serveur.
    """

    @extend_schema(parameters=[
        OpenApiParameter('srid', int, description='EPSG de sortie (défaut 4326)'),
    ])
    def get(self, request, pk):
        try:
            layer = Layer.objects.get(pk=pk)
        except Layer.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if layer.layer_type != Layer.VECTOR:
            return Response({'detail': "Couche raster : pas de GeoJSON vectoriel."},
                            status=status.HTTP_400_BAD_REQUEST)

        target = request.query_params.get('srid', 4326)
        try:
            target = crs_mod.validate_srid(target)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        out = []
        for feat in layer.features.all().iterator():
            geom: GEOSGeometry = feat.geom
            if target != 4326:
                geom = geom.clone()
                geom.transform(target)
            out.append({
                'type': 'Feature',
                'geometry': json.loads(geom.geojson),
                'properties': feat.properties,
                'id': feat.pk,
            })
        return Response({
            'type': 'FeatureCollection',
            'crs': {'type': 'name', 'properties': {'name': f'EPSG:{target}'}},
            'features': out,
        })


# ──────────────────────────────────────────────────────────────────────────────
# SYSTÈMES DE COORDONNÉES (Feature 2)
# ──────────────────────────────────────────────────────────────────────────────
class CRSListView(APIView):
    """
    GET /api/crs/            — liste curatée des CRS français prioritaires.
    GET /api/crs/?srid=<n>   — valide/décrit n'importe quel EPSG.
    """

    @extend_schema(parameters=[OpenApiParameter('srid', int, required=False)])
    def get(self, request):
        srid = request.query_params.get('srid')
        if srid is not None:
            try:
                return Response(crs_mod.describe_srid(crs_mod.validate_srid(srid)))
            except ValueError as exc:
                return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(crs_mod.COMMON_CRS)


class TransformPointView(APIView):
    """
    POST /api/crs/transform-point/
        { "x": .., "y": .., "from_srid": .., "to_srid": .. }
    Convertit un point ponctuel entre deux CRS (Feature 2).
    """

    def post(self, request):
        d = request.data
        try:
            x = float(d['x']); y = float(d['y'])
            from_srid = crs_mod.validate_srid(d['from_srid'])
            to_srid = crs_mod.validate_srid(d['to_srid'])
        except (KeyError, TypeError, ValueError) as exc:
            return Response({'detail': f"Paramètres invalides : {exc}"},
                            status=status.HTTP_400_BAD_REQUEST)
        tx, ty = crs_mod.transform_point(x, y, from_srid, to_srid)
        return Response({'x': tx, 'y': ty, 'srid': to_srid})


# ──────────────────────────────────────────────────────────────────────────────
# MOTEUR DE CALCULS (Feature 3) + CONSTRUCTEUR / RECETTES (Feature 6)
# ──────────────────────────────────────────────────────────────────────────────
def _resolve_layers(ids):
    """Charge des couches par id en préservant l'ordre ; lève si l'une manque."""
    if not isinstance(ids, (list, tuple)):
        raise processing.ProcessingError("« inputs » doit être une liste d'identifiants de couche.")
    layers = []
    for lid in ids:
        # Un identifiant est un entier (ou sa forme texte) : tout le reste est
        # une entrée mal formée, pas une erreur interne.
        if isinstance(lid, bool) or not isinstance(lid, (int, str)) or not str(lid).isdecimal():
            raise processing.ProcessingError(f"Identifiant de couche invalide : {lid!r}.")
        try:
            layers.append(Layer.objects.get(pk=int(lid)))
        except Layer.DoesNotExist:
            raise processing.ProcessingError(f"Couche {lid} introuvable.")
    return layers


class ProcessingCatalogView(APIView):
    """GET /api/processings/ — catalogue des traitements disponibles (+ schéma des params)."""

    def get(self, request):
        return Response(processing.catalog())


class ProcessingRunView(APIView):
    """
    POST /api/processings/run/
        { "operation": "buffer", "inputs": [<layer_id>, ...], "params": {...}, "name": "opt" }
    Exécute un traitement unique → nouvelle couche (origine=calcul).
    """

    def post(self, request):
        d = request.data
        op = d.get('operation')
        inputs = d.get('inputs') or []
        params = d.get('params') or {}
        try:
            layers = _resolve_layers(inputs)
            layer = processing.run_operation(
                op, layers, params,
                out_name=d.get('name', ''),
                owner_email=getattr(request.user, 'email', ''),
                auth_header=request.headers.get('Authorization', ''),
            )
        except processing.ProcessingError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            LayerSerializer(layer, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


def _run_recipe(recipe: Recipe, owner_email: str, auth_header: str = '') -> Layer:
    """Exécute les étapes d'une recette dans l'ordre ; renvoie la couche finale."""
    outputs: list[Layer] = []          # sortie de chaque étape (par index)
    # `steps` est un JSON libre, enregistré tel quel : sa forme se vérifie ici.
    if not isinstance(recipe.steps, list):
        raise processing.ProcessingError("Recette mal formée : « steps » doit être une liste.")
    for i, step in enumerate(recipe.steps):
        if not isinstance(step, dict):
            raise processing.ProcessingError(f"Étape {i}: mal formée (objet attendu).")
        op = step.get('op')
        params = step.get('params') or {}
        refs = step.get('inputs') or []
        if not isinstance(refs, list):
            raise processing.ProcessingError(f"Étape {i}: « inputs » doit être une liste.")
        inputs = []
        for ref in refs:
            if not isinstance(ref, dict):
                raise processing.ProcessingError(f"Étape {i}: entrée mal formée {ref!r}.")
            if 'layer' in ref:
                inputs.append(_resolve_layers([ref['layer']])[0])
            elif 'step' in ref:
                idx = ref['step']
                if isinstance(idx, bool) or not isinstance(idx, int):
                    raise processing.ProcessingError(
                        f"Étape {i}: référence d'étape {idx!r} invalide."
                    )
                if idx < 0 or idx >= len(outputs):
                    raise processing.ProcessingError(
                        f"Étape {i}: référence d'étape {idx} invalide."
                    )
                inputs.append(outputs[idx])
            else:
                raise processing.ProcessingError(f"Étape {i}: entrée mal formée {ref}.")
        out = processing.run_operation(
            op, inputs, params,
            out_name=step.get('name', f"{recipe.name} — étape {i + 1}"),
            owner_email=owner_email,
            auth_header=auth_header,
        )
        out.metadata = {**out.metadata, 'recipe': recipe.name, 'recipe_step': i}
        out.save(update_fields=['metadata'])
        outputs.append(out)
    if not outputs:
        raise processing.ProcessingError("Recette vide : aucune étape.")
    return outputs[-1]


class RecipesView(APIView):
    """
    GET  /api/recipes/  — liste des recettes.
    POST /api/recipes/  — crée une recette ({ name, steps }).
    """

    def get(self, request):
        return Response(RecipeSerializer(Recipe.objects.all(), many=True, context={'request': request}).data)

    def post(self, request):
        ser = RecipeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        recipe = ser.save(owner_email=getattr(request.user, 'email', ''))
        return Response(RecipeSerializer(recipe, context={'request': request}).data,
                        status=status.HTTP_201_CREATED)


class RecipeDetailView(APIView):
    """GET / DELETE /api/recipes/<id>/."""

    def get(self, request, pk):
        try:
            return Response(RecipeSerializer(Recipe.objects.get(pk=pk), context={'request': request}).data)
        except Recipe.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk):
        try:
            Recipe.objects.get(pk=pk).delete()
        except Recipe.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class RecipeRunView(APIView):
    """POST /api/recipes/<id>/run/ — rejoue la recette → couche résultat."""

    def post(self, request, pk):
        try:
            recipe = Recipe.objects.get(pk=pk)
        except Recipe.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            layer = _run_recipe(
                recipe, getattr(request.user, 'email', ''),
                auth_header=request.headers.get('Authorization', ''),
            )
        except processing.ProcessingError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        recipe.result_layer = layer
        recipe.save(update_fields=['result_layer'])
        return Response(
            LayerSerializer(layer, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


# ──────────────────────────────────────────────────────────────────────────────
# MÉTÉO-FRANCE — grandeurs, lancement de job async, suivi (Feature 4)
# ──────────────────────────────────────────────────────────────────────────────
class MeteoOptionsView(APIView):
    """GET /api/meteo/options/ — grandeurs, indicateurs, classifications, rampes (pour l'UI)."""

    def get(self, request):
        return Response({
            'grandeurs': [
                {'key': k, 'label': v['label'], 'unit': v['unit']}
                for k, v in ind_mod.GRANDEURS.items()
            ],
            'indicators': ind_mod.catalog(),
            'classifications': choro_mod.CLASSIFICATIONS,
            'ramps': list(choro_mod.RAMPS.keys()),
        })


METEO_YEAR_MIN = 1950   # borne basse du formulaire de la page Météo


def _meteo_key_of(user) -> str:
    """Clé Météo-France en clair du coffre de `user`, ou `''`.

    Une valeur indéchiffrable en base est rendue `''` par `EncryptedTextField` :
    elle compte comme absente.
    """
    email = getattr(user, 'email', '') or ''
    if not email:
        return ''
    cred = MeteoCredential.objects.filter(owner_email=email).first()
    return (cred.api_key or '').strip() if cred else ''


class MeteoKeyView(APIView):
    """
    Coffre de la clé Météo-France de l'utilisateur connecté (chantier « failles », I3).

    Coffre PAR UTILISATEUR (clé = email du jeton) : l'identifiant applicatif
    Météo-France est propre à un compte du portail et porte son quota.

    GET  /api/meteo/key/ → `{"meteo_key_configured": true|false}` — jamais la valeur,
         ni un extrait.
    PUT  /api/meteo/key/ `{"meteo_key": "<valeur>"}` → 204 ; chaîne vide ⇒ la ligne
         est supprimée.
    """

    def get(self, request):
        return Response({'meteo_key_configured': bool(_meteo_key_of(request.user))})

    def put(self, request):
        email = getattr(request.user, 'email', '') or ''
        value = request.data.get('meteo_key') if hasattr(request.data, 'get') else None
        if not email:
            return Response({'detail': "Compte sans email."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(value, str):
            return Response({'detail': "Champ 'meteo_key' (chaîne) attendu."},
                            status=status.HTTP_400_BAD_REQUEST)
        value = value.strip()
        if len(value) > 4096:
            return Response({'detail': "Clé trop longue."}, status=status.HTTP_400_BAD_REQUEST)
        if not value:
            MeteoCredential.objects.filter(owner_email=email).delete()
        else:
            MeteoCredential.objects.update_or_create(owner_email=email,
                                                     defaults={'api_key': value})
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeteoJobLaunchView(APIView):
    """
    POST /api/meteo/jobs/ — lance la construction async d'une carte Météo-France.
    La clé API est lue dans le coffre de l'utilisateur (`MeteoCredential`, chiffré,
    cf. `MeteoKeyView`) — le navigateur ne l'envoie plus (l'en-tête `X-Meteo-Key`
    n'est plus lu). Elle est déposée en Redis éphémère ; seul un jeton opaque
    transite vers le worker (jamais dans les arguments de la tâche ni dans `Job`).
    Corps : { grandeur, year_start, year_end?, indicator, indicator_params?,
              classification?, n_classes?, ramp?, max_stations?, quality_thresholds? }
    `year_end` optionnel : absent ou égal à `year_start` → une seule année (comportement
    historique) ; supérieur → période pluriannuelle (une requête DPClim par année, cf.
    `tasks._compute_indicator`).
    """

    def post(self, request):
        api_key = _meteo_key_of(request.user)
        if not api_key:
            return Response(
                {'detail': "Aucune clé Météo-France enregistrée pour votre compte : "
                           "enregistrez-la d'abord (PUT /api/meteo/key/)."},
                status=status.HTTP_400_BAD_REQUEST)
        d = request.data
        if d.get('grandeur') not in ind_mod.GRANDEURS:
            return Response({'detail': "Grandeur invalide."}, status=status.HTTP_400_BAD_REQUEST)
        if d.get('indicator') not in ind_mod.INDICATORS:
            return Response({'detail': "Indicateur invalide."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            year_start = int(d.get('year_start'))
            year_end = int(d.get('year_end') or year_start)
        except (TypeError, ValueError):
            return Response({'detail': "Année invalide."}, status=status.HTTP_400_BAD_REQUEST)
        if year_end < year_start:
            return Response(
                {'detail': "L'année de fin doit être postérieure ou égale à l'année de début."},
                status=status.HTTP_400_BAD_REQUEST)
        # Mêmes bornes que le formulaire (1950), jusqu'à l'année en cours : une année hors
        # bornes partait au worker (une requête DPClim par année et par station).
        if year_start < METEO_YEAR_MIN or year_end > timezone.now().year:
            return Response(
                {'detail': f"Années de {METEO_YEAR_MIN} à {timezone.now().year}."},
                status=status.HTTP_400_BAD_REQUEST)
        try:
            n_classes = int(d.get('n_classes', 5))
            max_stations = d.get('max_stations')
            if max_stations is not None:
                max_stations = int(max_stations)
                if isinstance(d.get('max_stations'), bool) or max_stations < 1:
                    raise ValueError
        except (TypeError, ValueError):
            return Response({'detail': "Nombre de classes ou de stations invalide."},
                            status=status.HTTP_400_BAD_REQUEST)
        # Un paramètre d'indicateur illisible ne se voyait qu'après le téléchargement de
        # toutes les stations (quota consommé, chaque calcul en échec) : refusé dès ici.
        indicator_params = d.get('indicator_params', {})
        if not isinstance(indicator_params, dict):
            return Response({'detail': "Paramètres de l'indicateur invalides."},
                            status=status.HTTP_400_BAD_REQUEST)
        for p in ind_mod.INDICATORS[d['indicator']]['params']:
            if p.get('type') == 'number' and p['name'] in indicator_params:
                try:
                    ok = math.isfinite(float(indicator_params[p['name']]))
                except (TypeError, ValueError):
                    ok = False
                if not ok:
                    return Response({'detail': f"« {p['label']} » : nombre attendu."},
                                    status=status.HTTP_400_BAD_REQUEST)

        params = {
            'grandeur': d['grandeur'],
            'year_start': year_start,
            'year_end': year_end,
            'indicator': d['indicator'],
            'indicator_params': indicator_params,
            'classification': d.get('classification', 'quantiles'),
            'n_classes': n_classes,
            'ramp': d.get('ramp', 'YlOrRd'),
            'max_stations': max_stations,
            'quality_thresholds': d.get('quality_thresholds', {}),
        }
        job = Job.objects.create(
            kind='meteofrance', status=Job.PENDING, params=params,
            owner_email=getattr(request.user, 'email', ''),
        )
        token = secret_store.put(api_key)             # clé éphémère en Redis
        build_meteo_choropleth.delay(job.id, token, params)
        return Response(JobSerializer(job).data, status=status.HTTP_202_ACCEPTED)


class JobsView(APIView):
    """GET /api/jobs/ — liste des jobs (récents)."""

    def get(self, request):
        return Response(JobSerializer(Job.objects.all()[:50], many=True).data)


class JobDetailView(APIView):
    """GET /api/jobs/<id>/ — état d'un job (polling frontend)."""

    def get(self, request, pk):
        try:
            return Response(JobSerializer(Job.objects.get(pk=pk)).data)
        except Job.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)


# ──────────────────────────────────────────────────────────────────────────────
# PUBLICATION OGC API – Features / QGIS (Lot 4)
# ──────────────────────────────────────────────────────────────────────────────
class LayerPublishView(APIView):
    """
    POST   /api/layers/<id>/publish/  — matérialise la couche dans carto_public
                                        (exposée par pg_featureserv) et renvoie les
                                        infos de connexion QGIS.
    GET    /api/layers/<id>/publish/  — infos de connexion si déjà publiée.
    DELETE /api/layers/<id>/publish/  — dépublie (supprime la table matérialisée).
    """

    def _layer(self, pk):
        try:
            return Layer.objects.get(pk=pk)
        except Layer.DoesNotExist:
            return None

    def get(self, request, pk):
        layer = self._layer(pk)
        if layer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if not layer.published_qgis:
            return Response({'published': False})
        return Response(publish_mod.connection_info(layer))

    def post(self, request, pk):
        layer = self._layer(pk)
        if layer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            info = publish_mod.publish_layer(layer)
        except publish_mod.PublishError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(info, status=status.HTTP_201_CREATED)

    def delete(self, request, pk):
        layer = self._layer(pk)
        if layer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        publish_mod.unpublish_layer(layer)
        return Response(status=status.HTTP_204_NO_CONTENT)
