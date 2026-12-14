<script setup>
// components/organisms/ClusterDetail.vue
import { ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import H1Region from '~/components/atoms/H1Region.vue';
import FieldDetail from '~/components/atoms/FieldDetail.vue';
import OptionsDropdown from '~/components/molecules/OptionsDropdown.vue';
import DropdownOption from '~/components/atoms/DropdownOption.vue';
import { formatDate } from '~/utils/date';
import { openAuthenticatedFileUrl } from '~/utils/open-authenticated-file';
import Time from '~/components/atoms/Time.vue';

const { $AddressHelper } = useNuxtApp();

const { t } = useI18n();

const props = defineProps({
  id: Number, // ID de l'element
  data: Object,
  nozzles: Object,
  canChange: {
    type: Boolean,
    default: true
  },
  isSubRegion: {
    type: Boolean,
    default: false
  }
});

const emit = defineEmits(['show-detail', 'clickChangeStatus']);

const showDetail = function (component, id, position_id) {
  emit('show-detail', { component: component, id: id, position_id: position_id })
}


const address = computed(() => {
  if (props.data) {
    let text = $AddressHelper.getAddressString(props.data);
    return text;
  }
  else {
    return '';
  }
});

</script>

<template>
  <div class="entity-detail">
  <div role="row" class="ed-row">
    <FieldDetail :label='$t("common.code")' :value=data.token></FieldDetail>
    <FieldDetail :label='$t("service_block.short_install_date")' :value=formatDate(data.installation_at)><Time
        :time="data.installation_at"></Time></FieldDetail>
  </div>
  <div role="row" class="ed-row items-center">
    <FieldDetail :label='$t("address_block.address")' :value="address || data.address_complete"></FieldDetail>
    <FieldDetail :label='$t("common.status")' :value="data.status?.name || data.token" class="items-center">
      <span>
        <AtomsColorBadge :color="data.status?.color" :value="data.status?.name"></AtomsColorBadge>
        <button v-if="canChange" class="px-2 py-1 text-gray-500" @click="emit('clickChangeStatus')">
          <Icon name="fa6-solid:pencil" />
        </button>
      </span>
    </FieldDetail>
  </div>

  <div role="row" class="ed-row">
    <FieldDetail :label='$t("service_block.bulletin")' :value=data.report_file>
      <!-- /media/ exigeix el token: un enllaç directe no l'envia -->
      <a v-if="data.report_file" :href="data.report_file" class="text-left" @click.prevent="openAuthenticatedFileUrl(data.report_file).catch(() => {})">
        <Icon name="fa6-solid:file-pdf" class="display-inline mr-2 text-lg" /> {{ t('common.download') }}
      </a>
      <span>-</span>
    </FieldDetail>
    <FieldDetail :label='$t("common.water")' :value="data.is_potable ? $t('service_block.potable') : $t('service_block.no_potable')"></FieldDetail>
  </div>

  <div role="row" class="ed-row">
    <FieldDetail :label='$t("service_block.usage_destination")' :value="data.usage_destination?.toUpperCase()"></FieldDetail>
    <FieldDetail :label='$t("service_block.nozzles")' :value=String(data.nb_nozzles)></FieldDetail>
  </div>

  <div role="row" class="ed-row">
    <FieldDetail :label='$t("connection")'>
      <span v-if="isSubRegion && data.connection">{{ data.connection?.token }}</span>
      <div v-else-if="data.connection" class="flex gap-2">
        <button @click="showDetail('ConnectionRegion', data.connection.id, null)"
          class="text-start text-sky-500 underline">{{ data.connection.token }}</button>
        <AtomsRedirectButton :id="data.connection.id" :path="'/service/connections/'" />
      </div>
      <span v-else>-</span>
    </FieldDetail>
    <FieldDetail :label='$t("route")'>
      <!-- Posicions dels punts de la bateria (la ruta és dels punts) -->
      <div class="flex flex-col gap-0.5">
        <template v-for="item in (data.routes?.positions || [])" :key="item.position_id">
          <span v-if="isSubRegion">{{ item.position_token }}</span>
          <button v-else @click="showDetail('RouteRegion', item.route_id, item.position_id)"
            class="text-start text-sky-500 underline">{{ item.position_token }}</button>
          <span v-if="(data.routes?.positions || []).length > 1" class="text-xs text-slate-500">
            {{ $t('service_block.route_cluster_points_count', { count: item.supply_points }) }}
          </span>
        </template>
        <span v-if="data.routes?.without_route" class="text-xs text-amber-700">
          {{ $t('service_block.route_cluster_without_route', { count: data.routes.without_route }) }}
        </span>
        <span v-if="!(data.routes?.positions || []).length && !data.routes?.without_route">-</span>
      </div>
    </FieldDetail>
  </div>

  <hr class="my-2" />
  </div>
</template>

<style scoped>
/*
 * La fitxa s'adapta a l'amplada del panell on és (no de la finestra): en un panell estret,
 * les files de dues columnes passen a una sola i els valors llargs salten de línia.
 */
.entity-detail {
  container-type: inline-size;
}

.ed-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.ed-row > * {
  min-width: 0;
  overflow-wrap: anywhere;
}

@container (max-width: 560px) {
  .ed-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
